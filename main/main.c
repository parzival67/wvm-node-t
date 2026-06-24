#include "driver/gpio.h"
#include "driver/spi_master.h"
#include "esp_event.h"
#include "esp_http_client.h"
#include "esp_https_ota.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_pm.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "iis3dwb_port.h"
#include "iis3dwb_reg.h"
#include "lwip/sockets.h"
#include "nvs.h"
#include "nvs_flash.h"
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

// ===============================================
// USER CONFIG — CHANGE ONLY THIS SECTION
// ===============================================
#define WIFI_SSID "WINSDC-8"
#define WIFI_PASSWORD "123456789"

#define STATIC_IP "192.168.137.69"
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
static volatile uint32_t g_fifo_overrun_count = 0;

// ===============================================
// GLOBAL STATE
// ===============================================
static volatile bool wifi_connected = false;
static volatile bool streaming_enabled = false;
struct sockaddr_in g_udp_dest = {
    .sin_family = AF_INET, .sin_addr.s_addr = 0, .sin_port = 0};

spi_device_handle_t iis3dwb_spi;
static QueueHandle_t fifo_queue;

// Buffers
static iis3dwb_fifo_out_raw_t g_raw_fifo[FIFO_BATCH_SIZE];

typedef enum { AXIS_X = 0, AXIS_Y = 1, AXIS_Z = 2 } axis_select_t;

static volatile axis_select_t g_selected_axis = AXIS_X;

typedef struct __attribute__((packed)) {
  uint32_t seq;
  int16_t data[1024];
  uint16_t count;
  uint64_t timestamp_us;
  uint8_t axis;
} fifo_packet_t;

static fifo_packet_t g_packet;

// ===============================================
// SELF-TEST & CALIBRATION TYPES
// ===============================================
#define ST_MIN_MG 800.0f  // AN5444: minimum acceptable delta
#define ST_MAX_MG 3200.0f // AN5444: maximum acceptable delta
#define ST_SAMPLES_DISCARD 10
#define ST_SAMPLES_AVERAGE 5
#define CAL_SAMPLES_DISCARD 20
#define CAL_SAMPLES_AVERAGE 50
#define NVS_CAL_NAMESPACE "iis3dwb_cal"

typedef struct {
  bool passed;
  float delta_x_mg;
  float delta_y_mg;
  float delta_z_mg;
  char detail[256];
} self_test_result_t;

typedef struct {
  bool success;
  float offset_x_mg;
  float offset_y_mg;
  float offset_z_mg;
  char detail[256];
} calibration_result_t;

// Calibration state (tracks whether offsets are active)
static bool g_calibration_active = false;
static float g_cal_offset_x_mg = 0;
static float g_cal_offset_y_mg = 0;
static float g_cal_offset_z_mg = 0;

// Forward declarations
static void sensor_start_streaming(stmdev_ctx_t *ctx);
static void sensor_power_down(stmdev_ctx_t *ctx);
static const char *state_to_string(system_state_t state);
static int fs_to_int(iis3dwb_fs_xl_t fs);
static self_test_result_t perform_self_test(stmdev_ctx_t *ctx);
static calibration_result_t perform_calibration(stmdev_ctx_t *ctx);
static void nvs_save_calibration(float x, float y, float z);
static bool nvs_load_calibration(float *x, float *y, float *z);
static void apply_offset_registers(stmdev_ctx_t *ctx, float x_mg, float y_mg,
                                   float z_mg);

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

  // Software accumulator buffer to batch 1024 samples
  static int16_t accum_buf[1024];
  static uint16_t accum_count = 0;
  static uint32_t packet_seq = 0;

  // Double-buffer: use two packet buffers to avoid blocking on queue copy
  static fifo_packet_t pkt_buf[2];
  int pkt_idx = 0;

  while (1) {
    // Only read FIFO when actively streaming and WiFi is up
    if (g_system_state != STATE_STREAMING || !streaming_enabled ||
        !wifi_connected) {
      accum_count = 0;
      // Long delay when idle — lets CPU enter auto light sleep
      vTaskDelay(pdMS_TO_TICKS(200));
      continue;
    }

    // Check for FIFO overrun before reading
    iis3dwb_fifo_status_t fifo_status;
    iis3dwb_fifo_status_get(ctx, &fifo_status);
    uint16_t level = fifo_status.fifo_level;

    if (fifo_status.fifo_ovr) {
      g_fifo_overrun_count++;
      printf("[SENSOR] FIFO OVERRUN #%lu — flushing and resetting\n",
             (unsigned long)g_fifo_overrun_count);
      // Reset FIFO to clear overrun state
      iis3dwb_fifo_mode_set(ctx, IIS3DWB_BYPASS_MODE);
      vTaskDelay(pdMS_TO_TICKS(1));
      iis3dwb_fifo_mode_set(ctx, IIS3DWB_STREAM_MODE);
      accum_count = 0;
      continue;
    }

    if (level > 0) {
      // Empty the hardware FIFO in chunks of max 512 to prevent overflows
      uint16_t to_read = (level > FIFO_BATCH_SIZE) ? FIFO_BATCH_SIZE : level;
      iis3dwb_fifo_out_multi_raw_get(ctx, g_raw_fifo, to_read);
      uint64_t t2 = esp_timer_get_time();

      axis_select_t current_axis = g_selected_axis;

      for (uint16_t i = 0; i < to_read; i++) {
        int16_t sample = 0;
        if (current_axis == AXIS_X) {
          sample =
              (int16_t)(g_raw_fifo[i].data[1] << 8 | g_raw_fifo[i].data[0]);
        } else if (current_axis == AXIS_Y) {
          sample =
              (int16_t)(g_raw_fifo[i].data[3] << 8 | g_raw_fifo[i].data[2]);
        } else {
          sample =
              (int16_t)(g_raw_fifo[i].data[5] << 8 | g_raw_fifo[i].data[4]);
        }

        accum_buf[accum_count++] = sample;

        // When accumulator reaches 1024 samples, pack and send via
        // double-buffer
        if (accum_count >= 1024) {
          fifo_packet_t *pkt = &pkt_buf[pkt_idx];
          pkt->seq = packet_seq++;
          memcpy(pkt->data, accum_buf, sizeof(pkt->data));
          pkt->count = 1024;
          pkt->timestamp_us = t2;
          pkt->axis = (current_axis == AXIS_X)
                          ? 'X'
                          : ((current_axis == AXIS_Y) ? 'Y' : 'Z');

          if (xQueueSend(fifo_queue, pkt, 0) != pdPASS) {
            // Queue full, packet dropped, but sequence still incremented to
            // preserve continuity tracking on RX side
          }
          pkt_idx ^= 1; // Swap to other buffer
          accum_count = 0;
        }
      }

      // Update activity timestamp
      g_last_activity_us = t2;

      // Tight loop: yield immediately to re-check FIFO if more data may be
      // pending
      taskYIELD();
    } else {
      // FIFO empty — short delay before re-polling (1 tick)
      vTaskDelay(1);
    }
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

  // Enlarge send buffer for burst tolerance
  int sndbuf = 32768;
  setsockopt(sock, SOL_SOCKET, SO_SNDBUF, &sndbuf, sizeof(sndbuf));

  if (g_udp_dest.sin_addr.s_addr == 0) {
    g_udp_dest.sin_addr.s_addr = inet_addr(UDP_TARGET_IP);
    g_udp_dest.sin_port = htons(UDP_PORT);
    g_udp_dest.sin_family = AF_INET;
  }

  fifo_packet_t pkt;

  printf("[UDP] Ready transmission socket (Target: %s:%d, sndbuf=%d)\n",
         inet_ntoa(g_udp_dest.sin_addr), ntohs(g_udp_dest.sin_port), sndbuf);

  while (1) {
    if (xQueueReceive(fifo_queue, &pkt, pdMS_TO_TICKS(100)) == pdPASS &&
        streaming_enabled && wifi_connected) {
      int sent = sendto(sock, &pkt, sizeof(pkt), 0,
                        (struct sockaddr *)&g_udp_dest, sizeof(g_udp_dest));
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
// NVS CALIBRATION PERSISTENCE
// ===============================================
static void nvs_save_calibration(float x, float y, float z) {
  nvs_handle_t h;
  if (nvs_open(NVS_CAL_NAMESPACE, NVS_READWRITE, &h) != ESP_OK) {
    printf("[CAL] WARNING: Could not open NVS for write\n");
    return;
  }
  // Store as int32 in micro-g for precision (float → int32 * 1000)
  nvs_set_i32(h, "off_x", (int32_t)roundf(x * 1000.0f));
  nvs_set_i32(h, "off_y", (int32_t)roundf(y * 1000.0f));
  nvs_set_i32(h, "off_z", (int32_t)roundf(z * 1000.0f));
  nvs_commit(h);
  nvs_close(h);
  printf("[CAL] Offsets saved to NVS\n");
}

static bool nvs_load_calibration(float *x, float *y, float *z) {
  nvs_handle_t h;
  if (nvs_open(NVS_CAL_NAMESPACE, NVS_READONLY, &h) != ESP_OK) {
    return false;
  }
  int32_t ix = 0, iy = 0, iz = 0;
  esp_err_t e1 = nvs_get_i32(h, "off_x", &ix);
  esp_err_t e2 = nvs_get_i32(h, "off_y", &iy);
  esp_err_t e3 = nvs_get_i32(h, "off_z", &iz);
  nvs_close(h);
  if (e1 != ESP_OK || e2 != ESP_OK || e3 != ESP_OK) {
    return false;
  }
  *x = (float)ix / 1000.0f;
  *y = (float)iy / 1000.0f;
  *z = (float)iz / 1000.0f;
  return true;
}

// ===============================================
// APPLY OFFSET REGISTERS
// ===============================================
static void apply_offset_registers(stmdev_ctx_t *ctx, float x_mg, float y_mg,
                                   float z_mg) {
  // Determine weight: use 1 mg/LSB if all offsets fit in [-127,127]
  float max_abs = fmaxf(fabsf(x_mg), fmaxf(fabsf(y_mg), fabsf(z_mg)));
  iis3dwb_usr_off_w_t weight;
  float lsb;
  if (max_abs <= 127.0f) {
    weight = IIS3DWB_LSb_1mg;
    lsb = 1.0f;
  } else {
    weight = IIS3DWB_LSb_16mg;
    lsb = 16.0f;
  }

  int8_t reg_x = (int8_t)fmaxf(-127.0f, fminf(127.0f, roundf(x_mg / lsb)));
  int8_t reg_y = (int8_t)fmaxf(-127.0f, fminf(127.0f, roundf(y_mg / lsb)));
  int8_t reg_z = (int8_t)fmaxf(-127.0f, fminf(127.0f, roundf(z_mg / lsb)));

  iis3dwb_xl_offset_weight_set(ctx, weight);
  iis3dwb_xl_usr_offset_x_set(ctx, (uint8_t *)&reg_x);
  iis3dwb_xl_usr_offset_y_set(ctx, (uint8_t *)&reg_y);
  iis3dwb_xl_usr_offset_z_set(ctx, (uint8_t *)&reg_z);
  iis3dwb_usr_offset_block_set(ctx, 1); // Enable usr_off_on_out

  printf("[CAL] Offset registers set: X=%d Y=%d Z=%d (weight=%.0f mg/LSB)\n",
         reg_x, reg_y, reg_z, lsb);
}

// ===============================================
// SELF-TEST (AN5444 procedure)
// ===============================================
static self_test_result_t perform_self_test(stmdev_ctx_t *ctx) {
  self_test_result_t result = {.passed = false};
  int16_t raw[3];
  float baseline[3] = {0}, stimulated[3] = {0};

  // Step 1: Configure for self-test (FS = ±4g, ODR = 26.7kHz, BDU = 1)
  iis3dwb_xl_full_scale_set(ctx, IIS3DWB_4g);
  iis3dwb_block_data_update_set(ctx, 1);
  iis3dwb_xl_self_test_set(ctx, IIS3DWB_XL_ST_DISABLE);
  iis3dwb_xl_data_rate_set(ctx, IIS3DWB_XL_ODR_26k7Hz);

  // Step 2: Wait for output to stabilize
  vTaskDelay(pdMS_TO_TICKS(100));

  // Step 3: Discard first samples, then average for baseline
  for (int i = 0; i < ST_SAMPLES_DISCARD; i++) {
    uint8_t drdy = 0;
    do {
      iis3dwb_xl_flag_data_ready_get(ctx, &drdy);
    } while (!drdy);
    iis3dwb_acceleration_raw_get(ctx, raw);
  }
  for (int i = 0; i < ST_SAMPLES_AVERAGE; i++) {
    uint8_t drdy = 0;
    do {
      iis3dwb_xl_flag_data_ready_get(ctx, &drdy);
    } while (!drdy);
    iis3dwb_acceleration_raw_get(ctx, raw);
    baseline[0] += iis3dwb_from_fs4g_to_mg(raw[0]);
    baseline[1] += iis3dwb_from_fs4g_to_mg(raw[1]);
    baseline[2] += iis3dwb_from_fs4g_to_mg(raw[2]);
  }
  for (int i = 0; i < 3; i++)
    baseline[i] /= ST_SAMPLES_AVERAGE;

  // Step 4: Enable positive self-test
  iis3dwb_xl_self_test_set(ctx, IIS3DWB_XL_ST_POSITIVE);
  vTaskDelay(pdMS_TO_TICKS(100));

  // Step 5: Discard + average stimulated readings
  for (int i = 0; i < ST_SAMPLES_DISCARD; i++) {
    uint8_t drdy = 0;
    do {
      iis3dwb_xl_flag_data_ready_get(ctx, &drdy);
    } while (!drdy);
    iis3dwb_acceleration_raw_get(ctx, raw);
  }
  for (int i = 0; i < ST_SAMPLES_AVERAGE; i++) {
    uint8_t drdy = 0;
    do {
      iis3dwb_xl_flag_data_ready_get(ctx, &drdy);
    } while (!drdy);
    iis3dwb_acceleration_raw_get(ctx, raw);
    stimulated[0] += iis3dwb_from_fs4g_to_mg(raw[0]);
    stimulated[1] += iis3dwb_from_fs4g_to_mg(raw[1]);
    stimulated[2] += iis3dwb_from_fs4g_to_mg(raw[2]);
  }
  for (int i = 0; i < 3; i++)
    stimulated[i] /= ST_SAMPLES_AVERAGE;

  // Step 6: Compute deltas
  result.delta_x_mg = fabsf(stimulated[0] - baseline[0]);
  result.delta_y_mg = fabsf(stimulated[1] - baseline[1]);
  result.delta_z_mg = fabsf(stimulated[2] - baseline[2]);

  // Step 7: Check pass/fail
  result.passed =
      (result.delta_x_mg >= ST_MIN_MG && result.delta_x_mg <= ST_MAX_MG) &&
      (result.delta_y_mg >= ST_MIN_MG && result.delta_y_mg <= ST_MAX_MG) &&
      (result.delta_z_mg >= ST_MIN_MG && result.delta_z_mg <= ST_MAX_MG);

  // Step 8: Disable self-test, power down
  iis3dwb_xl_self_test_set(ctx, IIS3DWB_XL_ST_DISABLE);
  iis3dwb_xl_data_rate_set(ctx, IIS3DWB_XL_ODR_OFF);

  // Step 9: Restore user FS
  iis3dwb_xl_full_scale_set(ctx, g_full_scale);

  snprintf(result.detail, sizeof(result.detail),
           "%s\n"
           "  X: %.1f mg [%s]\n"
           "  Y: %.1f mg [%s]\n"
           "  Z: %.1f mg [%s]\n"
           "  Limits: %.0f – %.0f mg\n",
           result.passed ? "SELF-TEST: PASS" : "SELF-TEST: FAIL",
           result.delta_x_mg,
           (result.delta_x_mg >= ST_MIN_MG && result.delta_x_mg <= ST_MAX_MG)
               ? "OK"
               : "FAIL",
           result.delta_y_mg,
           (result.delta_y_mg >= ST_MIN_MG && result.delta_y_mg <= ST_MAX_MG)
               ? "OK"
               : "FAIL",
           result.delta_z_mg,
           (result.delta_z_mg >= ST_MIN_MG && result.delta_z_mg <= ST_MAX_MG)
               ? "OK"
               : "FAIL",
           ST_MIN_MG, ST_MAX_MG);

  printf("[SELF-TEST] %s\n", result.detail);
  return result;
}

// ===============================================
// ZERO-G OFFSET CALIBRATION
// ===============================================
static calibration_result_t perform_calibration(stmdev_ctx_t *ctx) {
  calibration_result_t result = {.success = false};
  int16_t raw[3];
  float mean[3] = {0};

  // Step 1: Configure (FS = ±4g, ODR = 26.7kHz, BDU = 1)
  // Disable any existing user offset while measuring
  iis3dwb_usr_offset_block_set(ctx, 0);
  iis3dwb_xl_full_scale_set(ctx, IIS3DWB_4g);
  iis3dwb_block_data_update_set(ctx, 1);
  iis3dwb_xl_data_rate_set(ctx, IIS3DWB_XL_ODR_26k7Hz);

  // Step 2: Wait for output to stabilize
  vTaskDelay(pdMS_TO_TICKS(200));

  // Step 3: Discard first samples
  for (int i = 0; i < CAL_SAMPLES_DISCARD; i++) {
    uint8_t drdy = 0;
    do {
      iis3dwb_xl_flag_data_ready_get(ctx, &drdy);
    } while (!drdy);
    iis3dwb_acceleration_raw_get(ctx, raw);
  }

  // Step 4: Average samples
  for (int i = 0; i < CAL_SAMPLES_AVERAGE; i++) {
    uint8_t drdy = 0;
    do {
      iis3dwb_xl_flag_data_ready_get(ctx, &drdy);
    } while (!drdy);
    iis3dwb_acceleration_raw_get(ctx, raw);
    mean[0] += iis3dwb_from_fs4g_to_mg(raw[0]);
    mean[1] += iis3dwb_from_fs4g_to_mg(raw[1]);
    mean[2] += iis3dwb_from_fs4g_to_mg(raw[2]);
  }
  for (int i = 0; i < 3; i++)
    mean[i] /= CAL_SAMPLES_AVERAGE;

  // Step 5: Compute offsets (expected at-rest: X=0, Y=0, Z=+1000 mg)
  result.offset_x_mg = -mean[0];
  result.offset_y_mg = -mean[1];
  result.offset_z_mg = -(mean[2] - 1000.0f);

  // Step 6: Apply offset registers
  apply_offset_registers(ctx, result.offset_x_mg, result.offset_y_mg,
                         result.offset_z_mg);

  // Step 7: Power down, restore user FS
  iis3dwb_xl_data_rate_set(ctx, IIS3DWB_XL_ODR_OFF);
  iis3dwb_xl_full_scale_set(ctx, g_full_scale);

  // Step 8: Save to NVS
  nvs_save_calibration(result.offset_x_mg, result.offset_y_mg,
                       result.offset_z_mg);

  // Update global state
  g_calibration_active = true;
  g_cal_offset_x_mg = result.offset_x_mg;
  g_cal_offset_y_mg = result.offset_y_mg;
  g_cal_offset_z_mg = result.offset_z_mg;

  result.success = true;
  snprintf(result.detail, sizeof(result.detail),
           "CALIBRATION: OK\n"
           "  Measured at-rest: X=%.1f Y=%.1f Z=%.1f mg\n"
           "  Offsets applied:  X=%.1f Y=%.1f Z=%.1f mg\n"
           "  Saved to NVS (persists across reboots)\n",
           mean[0], mean[1], mean[2], result.offset_x_mg, result.offset_y_mg,
           result.offset_z_mg);

  printf("[CAL] %s\n", result.detail);
  return result;
}

// ===============================================
// OTA UPDATE TASK
// ===============================================
void ota_update_task(void *pvParameter) {
  char *url = (char *)pvParameter;
  printf("[OTA] Starting OTA from URL: %s\n", url);

  esp_http_client_config_t config = {
      .url = url,
      .skip_cert_common_name_check = true,
  };

  esp_https_ota_config_t ota_config = {
      .http_config = &config,
  };

  esp_err_t ret = esp_https_ota(&ota_config);
  if (ret == ESP_OK) {
    printf("[OTA] OTA upgrade successful! Rebooting...\n");
    vTaskDelay(pdMS_TO_TICKS(1000));
    esp_restart();
  } else {
    printf("[OTA] OTA upgrade failed (err = %d)\n", ret);
  }

  free(url);
  vTaskDelete(NULL);
}

// ===============================================
// TCP CONTROL SERVER
// ===============================================
// Commands:
//   START     — power up sensor, begin streaming
//   STOP      — power down sensor, return to idle
//   SET_FS N  — change full-scale range (2/4/8/16)
//   STATUS    — report current state
//   SELF_TEST — run hardware self-test (must be IDLE)
//   CALIBRATE — run zero-g offset calibration (must be IDLE, flat surface)
//   OTA       - trigger over-the-air update (must be IDLE)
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
  printf("   → Commands: START | STOP | SET_FS N | STATUS | SELF_TEST | "
         "CALIBRATE | OTA <url>\n");

  while (1) {
    // accept() blocks here — CPU can auto-sleep while waiting
    int client = accept(sock, NULL, NULL);
    if (client < 0) {
      vTaskDelay(pdMS_TO_TICKS(100));
      continue;
    }

    char buf[256] = {0};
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
      if (strncmp(cmd, "START", 5) == 0) {
        int target_port = UDP_PORT;
        if (strlen(cmd) > 5 && cmd[5] == ' ') {
          sscanf(cmd + 6, "%d", &target_port);
        }

        struct sockaddr_in client_addr;
        socklen_t client_addr_len = sizeof(client_addr);
        if (getpeername(client, (struct sockaddr *)&client_addr,
                        &client_addr_len) == 0) {
          g_udp_dest.sin_addr = client_addr.sin_addr;
        } else {
          g_udp_dest.sin_addr.s_addr = inet_addr(UDP_TARGET_IP);
        }
        g_udp_dest.sin_port = htons(target_port);

        if (!wifi_connected) {
          send(client, "ERROR: WiFi not connected\n", 26, 0);
        } else if (g_system_state == STATE_STREAMING) {
          send(client, "OK: Already streaming\n", 22, 0);
        } else {
          // Disable WiFi power save for maximum throughput during streaming
          esp_wifi_set_ps(WIFI_PS_NONE);
          sensor_start_streaming(ctx);
          streaming_enabled = true;
          g_system_state = STATE_STREAMING;
          g_last_activity_us = esp_timer_get_time();

          char resp_buf[64];
          snprintf(resp_buf, sizeof(resp_buf), "OK: Streaming to %s:%d\n",
                   inet_ntoa(g_udp_dest.sin_addr), target_port);
          send(client, resp_buf, strlen(resp_buf), 0);
          printf("[STATE] IDLE → STREAMING (Target: %s:%d)\n",
                 inet_ntoa(g_udp_dest.sin_addr), target_port);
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
          // Re-enable WiFi power save when idle
          esp_wifi_set_ps(WIFI_PS_MIN_MODEM);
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
      // ---- SET_AXIS ----
      else if (strncmp(cmd, "SET_AXIS ", 9) == 0) {
        char axis_char = cmd[9];
        if (axis_char == 'X' || axis_char == 'x') {
          g_selected_axis = AXIS_X;
          send(client, "OK: Axis set to X\n", 18, 0);
          printf("[STATE] Axis set to X\n");
        } else if (axis_char == 'Y' || axis_char == 'y') {
          g_selected_axis = AXIS_Y;
          send(client, "OK: Axis set to Y\n", 18, 0);
          printf("[STATE] Axis set to Y\n");
        } else if (axis_char == 'Z' || axis_char == 'z') {
          g_selected_axis = AXIS_Z;
          send(client, "OK: Axis set to Z\n", 18, 0);
          printf("[STATE] Axis set to Z\n");
        } else {
          send(client, "ERROR: Use X, Y, or Z\n", 22, 0);
        }
      }
      // ---- STATUS ----
      else if (strcmp(cmd, "STATUS") == 0) {
        char resp[256];
        uint64_t now = esp_timer_get_time();
        uint64_t idle_s = (now - g_last_activity_us) / 1000000ULL;
        int n = snprintf(
            resp, sizeof(resp),
            "State: %s | WiFi: %s | FS: ±%dg | Axis: %c | Idle: %llus | "
            "FIFO_OVR: %lu\n",
            state_to_string(g_system_state), wifi_connected ? "OK" : "DOWN",
            fs_to_int(g_full_scale),
            g_selected_axis == AXIS_X ? 'X'
                                      : (g_selected_axis == AXIS_Y ? 'Y' : 'Z'),
            (unsigned long long)idle_s, (unsigned long)g_fifo_overrun_count);
        if (g_calibration_active) {
          n +=
              snprintf(resp + n, sizeof(resp) - n,
                       "Cal: ACTIVE (X=%.1f Y=%.1f Z=%.1f mg)\n",
                       g_cal_offset_x_mg, g_cal_offset_y_mg, g_cal_offset_z_mg);
        } else {
          n += snprintf(resp + n, sizeof(resp) - n, "Cal: NONE\n");
        }
        send(client, resp, strlen(resp), 0);
      }
      // ---- SELF_TEST ----
      else if (strcmp(cmd, "SELF_TEST") == 0) {
        if (g_system_state != STATE_IDLE) {
          send(client, "ERROR: Must be IDLE (send STOP first)\n", 39, 0);
        } else {
          send(client, "Running self-test...\n", 21, 0);
          self_test_result_t st = perform_self_test(ctx);
          send(client, st.detail, strlen(st.detail), 0);
        }
      }
      // ---- CALIBRATE ----
      else if (strcmp(cmd, "CALIBRATE") == 0) {
        if (g_system_state != STATE_IDLE) {
          send(client, "ERROR: Must be IDLE (send STOP first)\n", 39, 0);
        } else {
          // Auto-run self-test first
          send(client, "Step 1/2: Running self-test...\n", 31, 0);
          self_test_result_t st = perform_self_test(ctx);
          send(client, st.detail, strlen(st.detail), 0);
          if (!st.passed) {
            send(client, "ERROR: Self-test FAILED — aborting calibration\n", 48,
                 0);
          } else {
            send(client,
                 "Step 2/2: Calibrating (keep sensor still on flat "
                 "surface)...\n",
                 59, 0);
            calibration_result_t cal = perform_calibration(ctx);
            send(client, cal.detail, strlen(cal.detail), 0);
          }
        }
      }
      // ---- OTA ----
      else if (strncmp(cmd, "OTA ", 4) == 0) {
        if (g_system_state != STATE_IDLE) {
          send(client, "ERROR: Must be IDLE (send STOP first)\n", 39, 0);
        } else {
          char *url = cmd + 4;
          while (*url && *url <= ' ') {
            url++;
          }
          if (strlen(url) == 0) {
            send(client, "ERROR: URL required\n", 20, 0);
          } else {
            char *ota_url = strdup(url);
            if (ota_url) {
              if (xTaskCreate(ota_update_task, "ota_task", 8192, ota_url, 5,
                              NULL) != pdPASS) {
                free(ota_url);
                send(client, "ERROR: Failed to create OTA task\n", 33, 0);
              } else {
                send(client, "OK: OTA task started\n", 21, 0);
              }
            } else {
              send(client, "ERROR: Out of memory\n", 21, 0);
            }
          }
        }
      }
      // ---- UNKNOWN ----
      else {
        send(client,
             "Commands: START STOP SET_FS N STATUS SELF_TEST CALIBRATE OTA "
             "<url>\n",
             67, 0);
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

  // Load saved calibration offsets from NVS (if any)
  {
    float cx, cy, cz;
    if (nvs_load_calibration(&cx, &cy, &cz)) {
      apply_offset_registers(&ctx, cx, cy, cz);
      g_calibration_active = true;
      g_cal_offset_x_mg = cx;
      g_cal_offset_y_mg = cy;
      g_cal_offset_z_mg = cz;
      printf("[CAL] Loaded from NVS: X=%.1f Y=%.1f Z=%.1f mg\n", cx, cy, cz);
    } else {
      printf("[CAL] No saved calibration found\n");
    }
  }

  // Initialize state
  g_system_state = STATE_IDLE;
  g_last_activity_us = esp_timer_get_time();

  // Enable WiFi power save mode (must be after wifi_start/connect)
  wifi_power_save_init();

  // Enable automatic light sleep
  power_management_init();

  fifo_queue = xQueueCreate(32, sizeof(fifo_packet_t));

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