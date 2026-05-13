#include "driver/gpio.h"
#include "driver/spi_master.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_pm.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "iis3dwb_port.h"
#include "iis3dwb_reg.h"
#include "lwip/sockets.h"
#include "nvs_flash.h"
#include <inttypes.h>
#include <stdio.h>
#include <string.h>


// ===============================================
// USER CONFIG — CHANGE ONLY THIS SECTION
// ===============================================
#define WIFI_SSID "WINSDC-8"
#define WIFI_PASSWORD "123456789"

#define STATIC_IP "192.168.137.63"
#define GATEWAY_IP "192.168.137.1"
#define NETMASK "255.255.255.0"

#define UDP_TARGET_IP "192.168.137.1"
#define UDP_PORT 12345
#define TCP_CONTROL_PORT 8888

// Sensor range (change runtime via TCP command: SET_FS 2/4/8/16)
static iis3dwb_fs_xl_t g_full_scale = IIS3DWB_4g;

// ===============================================
// POWER MANAGEMENT CONFIG
// ===============================================
// Auto-sleep: sensor powers down after this many seconds of idle (0 = disabled)
#define IDLE_TIMEOUT_SEC 300

// CPU frequency when streaming (max performance)
#define CPU_FREQ_MHZ_MAX 240
// CPU frequency when idle (lower = less power)
#define CPU_FREQ_MHZ_MIN 80

// ===============================================
// HARDWARE PINS
// ===============================================
#define IIS3DWB_MOSI 9
#define IIS3DWB_MISO 8
#define IIS3DWB_SCLK 7
#define IIS3DWB_CS 3
#define LED_BUILTIN                                                            \
  21 // GPIO21 for XIAO Seeed Studio ESP32S3 (inverted logic: LOW=on, HIGH=off)
#define FIFO_BATCH_SIZE 512

// ===============================================
// SYSTEM STATE MACHINE
// ===============================================
//
//   ┌──────────┐  TCP:START   ┌───────────┐
//   │   IDLE   │ ───────────→ │ STREAMING │
//   │ sensor   │              │ 26.7kHz   │
//   │ off,     │ ←─────────── │ FIFO→UDP  │
//   │ WiFi on, │  TCP:STOP    └───────────┘
//   │ CPU auto │  or idle
//   │ sleeps   │  timeout
//   └──────────┘
//
//   IDLE: sensor powered down, WiFi in power-save mode,
//         CPU auto-enters light sleep between WiFi beacons.
//         TCP server remains reachable at all times.
//
//   STREAMING: sensor at 26.7kHz, full CPU speed, UDP output.
//
typedef enum {
  STATE_IDLE,      // Sensor off, WiFi PS, CPU auto-sleeps. TCP reachable.
  STATE_STREAMING, // Sensor at 26.7kHz, full power, UDP streaming.
} system_state_t;

static volatile system_state_t g_system_state = STATE_IDLE;
static volatile uint64_t g_last_activity_us = 0;

// ===============================================
// GLOBAL STATE
// ===============================================
static volatile bool wifi_connected = false;
static volatile bool streaming_enabled = false;

spi_device_handle_t iis3dwb_spi;
static QueueHandle_t fifo_queue;

// Buffers
static iis3dwb_fifo_out_raw_t g_raw_fifo[FIFO_BATCH_SIZE];
typedef struct __attribute__((packed)) {
  uint32_t seq;
  int16_t x[512];
  int16_t y[512];
  int16_t z[512];
  uint16_t count;
  uint64_t timestamp_us;
} fifo_packet_t;

static fifo_packet_t g_packet;

// Forward declarations
static void sensor_start_streaming(stmdev_ctx_t *ctx);
static void sensor_power_down(stmdev_ctx_t *ctx);
static const char *state_to_string(system_state_t state);
static int fs_to_int(iis3dwb_fs_xl_t fs);

// ===============================================
// SENSOR INIT
// ===============================================
void iis3dwb_spi_init(void) {
  spi_bus_config_t buscfg = {
      .mosi_io_num = IIS3DWB_MOSI,
      .miso_io_num = IIS3DWB_MISO,
      .sclk_io_num = IIS3DWB_SCLK,
      .quadwp_io_num = -1,
      .quadhd_io_num = -1,
      .max_transfer_sz = 4096,
  };
  ESP_ERROR_CHECK(spi_bus_initialize(SPI2_HOST, &buscfg, SPI_DMA_CH_AUTO));

  spi_device_interface_config_t devcfg = {
      .clock_speed_hz = 10 * 1000 * 1000,
      .mode = 3,
      .spics_io_num = IIS3DWB_CS,
      .queue_size = 7,
  };
  ESP_ERROR_CHECK(spi_bus_add_device(SPI2_HOST, &devcfg, &iis3dwb_spi));
}

void iis3dwb_configure(stmdev_ctx_t *ctx) {
  iis3dwb_reset_set(ctx, 1);
  vTaskDelay(pdMS_TO_TICKS(10));
  iis3dwb_xl_full_scale_set(ctx, g_full_scale);
  iis3dwb_block_data_update_set(ctx, 1);
  iis3dwb_fifo_watermark_set(ctx, FIFO_BATCH_SIZE);
}

// Start the sensor for active streaming
static void sensor_start_streaming(stmdev_ctx_t *ctx) {
  // Reset FIFO to clear any stale data
  iis3dwb_fifo_mode_set(ctx, IIS3DWB_BYPASS_MODE);
  vTaskDelay(pdMS_TO_TICKS(5));
  iis3dwb_xl_data_rate_set(ctx, IIS3DWB_XL_ODR_26k7Hz);
  iis3dwb_fifo_xl_batch_set(ctx, IIS3DWB_XL_BATCHED_AT_26k7Hz);
  iis3dwb_fifo_mode_set(ctx, IIS3DWB_STREAM_MODE);
  vTaskDelay(pdMS_TO_TICKS(10));
  printf("[SENSOR] Started — 26.7kHz, FIFO stream mode\n");
}

// Power down the sensor completely (draws ~1µA in ODR_OFF)
static void sensor_power_down(stmdev_ctx_t *ctx) {
  iis3dwb_xl_data_rate_set(ctx, IIS3DWB_XL_ODR_OFF);
  iis3dwb_fifo_mode_set(ctx, IIS3DWB_BYPASS_MODE);
  printf("[SENSOR] Powered down (ODR_OFF)\n");
}

// ===============================================
// POWER MANAGEMENT — AUTO LIGHT SLEEP
// ===============================================
//
// How this works:
//   1. esp_pm_configure() enables automatic light sleep.
//   2. WiFi is set to power-save mode (WIFI_PS_MIN_MODEM).
//   3. When ALL FreeRTOS tasks are blocked (waiting on delays, queues, etc.),
//      the CPU automatically enters light sleep.
//   4. WiFi stays associated — it wakes at DTIM beacon intervals to check
//      for incoming packets. If a TCP packet arrives, the WiFi subsystem
//      wakes the CPU and the TCP task processes the command.
//   5. No GPIO wake pin needed. The TCP server is always reachable.
//
// Power profile:
//   IDLE:      ~5–15 mA (WiFi PS + auto light sleep between beacons)
//   STREAMING: ~200 mA  (full CPU + WiFi TX + sensor at 26.7kHz)
//
static void power_management_init(void) {
  // Configure ESP-IDF automatic power management
  esp_pm_config_t pm_config = {
      .max_freq_mhz = CPU_FREQ_MHZ_MAX,
      .min_freq_mhz = CPU_FREQ_MHZ_MIN,
      .light_sleep_enable = true,
  };
  esp_err_t err = esp_pm_configure(&pm_config);
  if (err == ESP_OK) {
    printf("[POWER] Auto light sleep enabled (CPU: %d–%d MHz)\n",
           CPU_FREQ_MHZ_MIN, CPU_FREQ_MHZ_MAX);
  } else {
    printf("[POWER] WARNING: Could not enable PM (err=%d). "
           "Check CONFIG_PM_ENABLE in sdkconfig.\n",
           err);
  }
}

static void wifi_power_save_init(void) {
  // Enable WiFi power save — station sleeps between DTIM beacons
  // MIN_MODEM: wakes at every DTIM interval (~100ms typical)
  // MAX_MODEM: wakes at listen_interval * DTIM (deeper sleep, higher latency)
  esp_err_t err = esp_wifi_set_ps(WIFI_PS_MIN_MODEM);
  if (err == ESP_OK) {
    printf("[POWER] WiFi power save: MIN_MODEM (wake at DTIM)\n");
  } else {
    printf("[POWER] WARNING: Could not set WiFi PS (err=%d)\n", err);
  }
}

// ===============================================
// WIFI WITH STATIC IP + RECONNECT
// ===============================================
static void event_handler(void *arg, esp_event_base_t event_base,
                          int32_t event_id, void *event_data) {
  if (event_base == WIFI_EVENT && event_id == WIFI_EVENT_STA_DISCONNECTED) {
    wifi_connected = false;
    streaming_enabled = false;
    if (g_system_state == STATE_STREAMING) {
      g_system_state = STATE_IDLE;
      printf("[STATE] WiFi lost during streaming → IDLE\n");
    }
    gpio_set_level(LED_BUILTIN, 1);
    printf("[WIFI] Disconnected — will retry in 5 seconds\n");
  } else if (event_base == IP_EVENT && event_id == IP_EVENT_STA_GOT_IP) {
    ip_event_got_ip_t *event = (ip_event_got_ip_t *)event_data;
    wifi_connected = true;
    gpio_set_level(LED_BUILTIN, 0); // Turn LED on when connected
    printf("[WIFI] CONNECTED! IP: " IPSTR " (Static: %s)\n",
           IP2STR(&event->ip_info.ip), STATIC_IP);
  }
}

void wifi_reconnect_task(void *pvParameters) {
  while (1) {
    if (!wifi_connected) {
      // Blink LED while disconnected
      gpio_set_level(LED_BUILTIN, 0);
      vTaskDelay(pdMS_TO_TICKS(1000));
      gpio_set_level(LED_BUILTIN, 1);
      vTaskDelay(pdMS_TO_TICKS(1000));

      if (!wifi_connected) {
        printf("[WIFI] Attempting reconnect...\n");
        esp_wifi_connect();
      }
    } else {
      if (g_system_state == STATE_STREAMING) {
        // Fast double-blink every 2s when streaming
        gpio_set_level(LED_BUILTIN, 0);
        vTaskDelay(pdMS_TO_TICKS(100));
        gpio_set_level(LED_BUILTIN, 1);
        vTaskDelay(pdMS_TO_TICKS(100));
        gpio_set_level(LED_BUILTIN, 0);
        vTaskDelay(pdMS_TO_TICKS(100));
        gpio_set_level(LED_BUILTIN, 1);
        vTaskDelay(pdMS_TO_TICKS(1700));
      } else {
        // Solid ON when idle — long delay lets CPU auto-sleep
        gpio_set_level(LED_BUILTIN, 0);
        vTaskDelay(pdMS_TO_TICKS(5000));
      }
    }
  }
}

void wifi_init(void) {
  esp_log_level_set("wifi", ESP_LOG_ERROR);
  ESP_ERROR_CHECK(esp_netif_init());
  ESP_ERROR_CHECK(esp_event_loop_create_default());
  esp_netif_t *sta_netif = esp_netif_create_default_wifi_sta();

  wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
  ESP_ERROR_CHECK(esp_wifi_init(&cfg));

  ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID,
                                             &event_handler, NULL));
  ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP,
                                             &event_handler, NULL));

  wifi_config_t wifi_config = {
      .sta =
          {
              .ssid = WIFI_SSID,
              .password = WIFI_PASSWORD,
              .threshold.authmode = WIFI_AUTH_WPA2_PSK,
          },
  };

  ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
  ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wifi_config));

  // === SET STATIC IP ===
  esp_netif_ip_info_t ip_info;
  esp_netif_str_to_ip4(STATIC_IP, &ip_info.ip);
  esp_netif_str_to_ip4(GATEWAY_IP, &ip_info.gw);
  esp_netif_str_to_ip4(NETMASK, &ip_info.netmask);

  ESP_ERROR_CHECK(esp_netif_dhcpc_stop(sta_netif)); // Disable DHCP
  ESP_ERROR_CHECK(esp_netif_set_ip_info(sta_netif, &ip_info));

  // Optional: set DNS to gateway
  esp_netif_dns_info_t dns;
  esp_netif_str_to_ip4(GATEWAY_IP, &dns.ip.u_addr.ip4);
  dns.ip.type = IPADDR_TYPE_V4;
  esp_netif_set_dns_info(sta_netif, ESP_NETIF_DNS_MAIN, &dns);

  ESP_ERROR_CHECK(esp_wifi_start());
  ESP_ERROR_CHECK(esp_wifi_connect());

  // Max TX power
  ESP_ERROR_CHECK(esp_wifi_set_max_tx_power(84)); // 21 dBm

  printf("[WIFI] Initializing with static IP %s → connecting to %s\n",
         STATIC_IP, WIFI_SSID);
}

// ===============================================
// IDLE TIMEOUT TASK (auto power-down sensor)
// ===============================================
void idle_monitor_task(void *pvParameters) {
  stmdev_ctx_t *ctx = (stmdev_ctx_t *)pvParameters;

  while (1) {
    // When streaming and idle timeout is enabled, check if we should stop
    if (g_system_state == STATE_STREAMING && IDLE_TIMEOUT_SEC > 0) {
      // Note: in streaming mode, g_last_activity_us is updated on every
      // FIFO batch read. If UDP queue is full or WiFi drops and no data
      // flows for IDLE_TIMEOUT_SEC, we auto-stop to save power.
      uint64_t now = esp_timer_get_time();
      uint64_t idle_us = now - g_last_activity_us;

      if (idle_us > (uint64_t)IDLE_TIMEOUT_SEC * 1000000ULL) {
        printf("[POWER] No data flow for %d seconds — stopping sensor\n",
               IDLE_TIMEOUT_SEC);
        streaming_enabled = false;
        sensor_power_down(ctx);
        g_system_state = STATE_IDLE;
        g_last_activity_us = now;
      }
    }

    // Long delay — lets CPU auto-sleep between checks
    vTaskDelay(pdMS_TO_TICKS(5000));
  }
}

// ===============================================
// SENSOR TASK
// ===============================================
void sensor_task(void *pvParameters) {
  stmdev_ctx_t *ctx = (stmdev_ctx_t *)pvParameters;

  while (1) {
    // Only read FIFO when actively streaming and WiFi is up
    if (g_system_state != STATE_STREAMING || !streaming_enabled ||
        !wifi_connected) {
      // Long delay when idle — lets CPU enter auto light sleep
      vTaskDelay(pdMS_TO_TICKS(200));
      continue;
    }

    uint16_t level = 0;
    iis3dwb_fifo_data_level_get(ctx, &level);

    if (level >= FIFO_BATCH_SIZE) {
      iis3dwb_fifo_out_multi_raw_get(ctx, g_raw_fifo, FIFO_BATCH_SIZE);
      uint64_t t2 = esp_timer_get_time();

      g_packet.count = FIFO_BATCH_SIZE;
      g_packet.timestamp_us = t2;

      for (int i = 0; i < FIFO_BATCH_SIZE; i++) {
        g_packet.x[i] =
            (int16_t)(g_raw_fifo[i].data[1] << 8 | g_raw_fifo[i].data[0]);
        g_packet.y[i] =
            (int16_t)(g_raw_fifo[i].data[3] << 8 | g_raw_fifo[i].data[2]);
        g_packet.z[i] =
            (int16_t)(g_raw_fifo[i].data[5] << 8 | g_raw_fifo[i].data[4]);
      }

      if (xQueueSend(fifo_queue, &g_packet, 0) != pdPASS) {
        printf("[WARN] UDP queue full — dropped batch\n");
      }

      // Update activity timestamp
      g_last_activity_us = t2;
    }
    vTaskDelay(1);
  }
}

// ===============================================
// UDP TRANSMISSION
// ===============================================
void transmission_task(void *pvParameters) {
  int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
  if (sock < 0) {
    printf("[UDP] Failed to create socket\n");
    vTaskDelete(NULL);
  }

  struct sockaddr_in dest = {.sin_addr.s_addr = inet_addr(UDP_TARGET_IP),
                             .sin_family = AF_INET,
                             .sin_port = htons(UDP_PORT)};

  fifo_packet_t pkt;

  printf("[UDP] Target: %s:%d\n", UDP_TARGET_IP, UDP_PORT);

  while (1) {
    if (xQueueReceive(fifo_queue, &pkt, pdMS_TO_TICKS(1000)) == pdPASS &&
        streaming_enabled && wifi_connected) {
      int sent = sendto(sock, &pkt, sizeof(pkt), 0, (struct sockaddr *)&dest,
                        sizeof(dest));
      if (sent < 0) {
        printf("[UDP ERROR] sendto() failed: %d\n", errno);
      }
    }
  }
}

// ===============================================
// UTILITY FUNCTIONS
// ===============================================
static const char *state_to_string(system_state_t state) {
  switch (state) {
  case STATE_IDLE:
    return "IDLE";
  case STATE_STREAMING:
    return "STREAMING";
  default:
    return "UNKNOWN";
  }
}

static int fs_to_int(iis3dwb_fs_xl_t fs) {
  switch (fs) {
  case IIS3DWB_2g:
    return 2;
  case IIS3DWB_4g:
    return 4;
  case IIS3DWB_8g:
    return 8;
  case IIS3DWB_16g:
    return 16;
  default:
    return 0;
  }
}

// ===============================================
// TCP CONTROL SERVER
// ===============================================
// Commands:
//   START    — power up sensor, begin streaming
//   STOP     — power down sensor, return to idle
//   SET_FS N — change full-scale range (2/4/8/16)
//   STATUS   — report current state
//
void remote_control_task(void *pvParameters) {
  stmdev_ctx_t *ctx = (stmdev_ctx_t *)pvParameters;

  int sock = socket(AF_INET, SOCK_STREAM, IPPROTO_IP);
  struct sockaddr_in addr = {.sin_family = AF_INET,
                             .sin_port = htons(TCP_CONTROL_PORT),
                             .sin_addr.s_addr = htonl(INADDR_ANY)};

  if (bind(sock, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
    printf("[TCP] Failed to bind socket\n");
    close(sock);
    vTaskDelete(NULL);
  }
  listen(sock, 1);

  printf("[TCP] Control server on port %d\n", TCP_CONTROL_PORT);
  printf("   → nc %s %d\n", STATIC_IP, TCP_CONTROL_PORT);
  printf("   → Commands: START | STOP | SET_FS N | STATUS\n");

  while (1) {
    // accept() blocks here — CPU can auto-sleep while waiting
    int client = accept(sock, NULL, NULL);
    if (client < 0) {
      vTaskDelay(pdMS_TO_TICKS(100));
      continue;
    }

    char buf[64] = {0};
    int len = recv(client, buf, sizeof(buf) - 1, 0);

    if (len > 0) {
      buf[len] = 0;
      char *cmd = buf;
      // Trim leading whitespace
      while (*cmd && *cmd <= ' ')
        cmd++;
      // Trim trailing whitespace
      char *end = cmd + strlen(cmd) - 1;
      while (end >= cmd && (*end == '\n' || *end == '\r' || *end <= ' ')) {
        *end = '\0';
        end--;
      }
      if (end < cmd || *cmd == '\0') {
        send(client, "Empty command\n", 14, 0);
        close(client);
        continue;
      }

      printf("[TCP ←] '%s' (state: %s)\n", cmd,
             state_to_string(g_system_state));

      // ---- START ----
      if (strcmp(cmd, "START") == 0) {
        if (!wifi_connected) {
          send(client, "ERROR: WiFi not connected\n", 26, 0);
        } else if (g_system_state == STATE_STREAMING) {
          send(client, "OK: Already streaming\n", 22, 0);
        } else {
          sensor_start_streaming(ctx);
          streaming_enabled = true;
          g_system_state = STATE_STREAMING;
          g_last_activity_us = esp_timer_get_time();
          send(client, "OK: Streaming @26.7kHz\n", 23, 0);
          printf("[STATE] IDLE → STREAMING\n");
        }
      }
      // ---- STOP ----
      else if (strcmp(cmd, "STOP") == 0) {
        if (g_system_state == STATE_IDLE) {
          send(client, "OK: Already idle\n", 17, 0);
        } else {
          streaming_enabled = false;
          sensor_power_down(ctx);
          g_system_state = STATE_IDLE;
          g_last_activity_us = esp_timer_get_time();
          send(client, "OK: Stopped (sensor off)\n", 25, 0);
          printf("[STATE] STREAMING → IDLE\n");
        }
      }
      // ---- SET_FS ----
      else if (strncmp(cmd, "SET_FS ", 7) == 0) {
        int fs = atoi(cmd + 7);
        iis3dwb_fs_xl_t new_fs;
        switch (fs) {
        case 2:
          new_fs = IIS3DWB_2g;
          break;
        case 4:
          new_fs = IIS3DWB_4g;
          break;
        case 8:
          new_fs = IIS3DWB_8g;
          break;
        case 16:
          new_fs = IIS3DWB_16g;
          break;
        default:
          new_fs = (iis3dwb_fs_xl_t)999;
        }
        if ((int)new_fs == 999) {
          send(client, "ERROR: Use 2,4,8,16\n", 20, 0);
        } else {
          g_full_scale = new_fs;
          iis3dwb_xl_full_scale_set(ctx, new_fs);
          char resp[48];
          snprintf(resp, sizeof(resp), "OK: Range ±%dg\n", fs);
          send(client, resp, strlen(resp), 0);
        }
      }
      // ---- STATUS ----
      else if (strcmp(cmd, "STATUS") == 0) {
        char resp[128];
        uint64_t now = esp_timer_get_time();
        uint64_t idle_s = (now - g_last_activity_us) / 1000000ULL;
        snprintf(resp, sizeof(resp),
                 "State: %s | WiFi: %s | FS: ±%dg | Idle: %llus\n",
                 state_to_string(g_system_state),
                 wifi_connected ? "OK" : "DOWN", fs_to_int(g_full_scale),
                 (unsigned long long)idle_s);
        send(client, resp, strlen(resp), 0);
      }
      // ---- UNKNOWN ----
      else {
        send(client, "Commands: START STOP SET_FS N STATUS\n", 37, 0);
      }
    }
    close(client);
  }
}

// ===============================================
// MAIN
// ===============================================
void app_main(void) {
  printf("\n=== WVM Node — IIS3DWB 26.7kHz Vibration Monitor ===\n");
  printf("=== Power Managed (Auto Light Sleep + WiFi PS)   ===\n\n");

  ESP_ERROR_CHECK(nvs_flash_init());

  // Initialize LED GPIO
  gpio_config_t io_conf = {
      .pin_bit_mask = (1ULL << LED_BUILTIN),
      .mode = GPIO_MODE_OUTPUT,
      .pull_up_en = GPIO_PULLUP_DISABLE,
      .pull_down_en = GPIO_PULLDOWN_DISABLE,
      .intr_type = GPIO_INTR_DISABLE,
  };
  gpio_config(&io_conf);
  gpio_set_level(LED_BUILTIN, 1); // Start with LED off (inverted logic)
  printf("[LED] GPIO %d initialized\n", LED_BUILTIN);

  wifi_init();
  iis3dwb_spi_init();

  stmdev_ctx_t ctx = {.read_reg = platform_read,
                      .write_reg = platform_write,
                      .handle = &iis3dwb_spi};

  uint8_t whoami = 0;
  iis3dwb_device_id_get(&ctx, &whoami);
  if (whoami != 0x7B) {
    printf("ERROR: IIS3DWB not found! (0x%02X)\n", whoami);
    while (1)
      vTaskDelay(1000);
  }
  printf("[SENSOR] IIS3DWB detected (0x7B)\n");

  // Configure sensor but keep powered down until START command
  iis3dwb_configure(&ctx);
  sensor_power_down(&ctx);

  // Initialize state
  g_system_state = STATE_IDLE;
  g_last_activity_us = esp_timer_get_time();

  // Enable WiFi power save mode (must be after wifi_start/connect)
  wifi_power_save_init();

  // Enable automatic light sleep
  power_management_init();

  fifo_queue = xQueueCreate(8, sizeof(fifo_packet_t));

  // Create tasks
  xTaskCreatePinnedToCore(sensor_task, "Sensor", 8192, &ctx, 5, NULL, 0);
  xTaskCreatePinnedToCore(transmission_task, "UDP_Tx", 12288, NULL, 4, NULL, 1);
  xTaskCreatePinnedToCore(remote_control_task, "TCP_Ctrl", 8192, &ctx, 3, NULL,
                          1);
  xTaskCreatePinnedToCore(wifi_reconnect_task, "WiFiRecon", 4096, NULL, 1, NULL,
                          0);
  xTaskCreatePinnedToCore(idle_monitor_task, "IdleMon", 4096, &ctx, 2, NULL, 0);

  printf("\n[SYSTEM] Ready — IDLE state (sensor off, WiFi PS active)\n");
  printf("[POWER] CPU auto-sleeps when idle. TCP server always reachable.\n");
  if (IDLE_TIMEOUT_SEC > 0) {
    printf("[POWER] Auto-stop streaming after %d seconds of no data flow\n",
           IDLE_TIMEOUT_SEC);
  }
  printf("[SYSTEM] Send 'START' via TCP to begin vibration monitoring\n\n");

  while (1) {
    vTaskDelay(pdMS_TO_TICKS(30000));
  }
}