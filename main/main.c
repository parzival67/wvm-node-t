#include <stdio.h>
#include <string.h>
#include <inttypes.h>
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "nvs_flash.h"
#include "lwip/sockets.h"
#include "esp_timer.h"
#include "driver/spi_master.h"
#include "driver/gpio.h"
#include "iis3dwb_reg.h"
#include "iis3dwb_port.h"
#include "esp_log.h"

// ===============================================
// USER CONFIG — CHANGE ONLY THIS SECTION
// ===============================================
#define WIFI_SSID           "WINSDC-8"
#define WIFI_PASSWORD       "123456789"

#define STATIC_IP           "192.168.137.62"
#define GATEWAY_IP          "192.168.137.1"
#define NETMASK             "255.255.255.0"

#define UDP_TARGET_IP       "192.168.137.1"
#define UDP_PORT            12345
#define TCP_CONTROL_PORT    8888

// Sensor range (change runtime via TCP command: SET_FS 2/4/8/16)
static iis3dwb_fs_xl_t g_full_scale = IIS3DWB_4g;

// ===============================================
// HARDWARE PINS
// ===============================================
#define IIS3DWB_MOSI  9
#define IIS3DWB_MISO  8
#define IIS3DWB_SCLK  7
#define IIS3DWB_CS    3
#define LED_BUILTIN   21  // GPIO21 for XIAO Seeed Studio ESP32S3 (inverted logic: LOW=on, HIGH=off)
#define FIFO_BATCH_SIZE 512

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
    iis3dwb_xl_data_rate_set(ctx, IIS3DWB_XL_ODR_26k7Hz);
    iis3dwb_xl_full_scale_set(ctx, g_full_scale);
    iis3dwb_block_data_update_set(ctx, 1);
    iis3dwb_fifo_mode_set(ctx, IIS3DWB_STREAM_MODE);
    vTaskDelay(10);
    iis3dwb_fifo_mode_set(ctx, IIS3DWB_STREAM_MODE);
    iis3dwb_fifo_xl_batch_set(ctx, IIS3DWB_XL_BATCHED_AT_26k7Hz);
    iis3dwb_fifo_watermark_set(ctx, FIFO_BATCH_SIZE);
}

// ===============================================
// WIFI WITH STATIC IP + 5s RECONNECT
// ===============================================
static void event_handler(void* arg, esp_event_base_t event_base, int32_t event_id, void* event_data) {
    if (event_base == WIFI_EVENT && event_id == WIFI_EVENT_STA_DISCONNECTED) {
        wifi_connected = false;
        streaming_enabled = false;
        gpio_set_level(LED_BUILTIN, 1);
        printf("[WIFI] Disconnected — will retry in 5 seconds\n");
    } 
    else if (event_base == IP_EVENT && event_id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t* event = (ip_event_got_ip_t*) event_data;
        wifi_connected = true;
        gpio_set_level(LED_BUILTIN, 0);  // Turn LED on when connected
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
            // When connected, ensure LED stays on
            gpio_set_level(LED_BUILTIN, 0);
            vTaskDelay(pdMS_TO_TICKS(10000));
        }
    }
}

void wifi_init(void) {
    esp_log_level_set("wifi", ESP_LOG_ERROR);
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_t *sta_netif = esp_netif_create_default_wifi_sta();

    // esp_log_level_set("wifi", ESP_LOG_ERROR);

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));

    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, &event_handler, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, &event_handler, NULL));

    wifi_config_t wifi_config = {
        .sta = {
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

    ESP_ERROR_CHECK(esp_netif_dhcpc_stop(sta_netif));  // Disable DHCP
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

    printf("[WIFI] Initializing with static IP %s → connecting to %s\n", STATIC_IP, WIFI_SSID);
}

// ===============================================
// SENSOR TASK
// ===============================================
void sensor_task(void *pvParameters) {
    stmdev_ctx_t *ctx = (stmdev_ctx_t *)pvParameters;

    while (1) {
        if (!streaming_enabled || !wifi_connected) {
            vTaskDelay(pdMS_TO_TICKS(100));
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
                g_packet.x[i] = (int16_t)(g_raw_fifo[i].data[1] << 8 | g_raw_fifo[i].data[0]);
                g_packet.y[i] = (int16_t)(g_raw_fifo[i].data[3] << 8 | g_raw_fifo[i].data[2]);
                g_packet.z[i] = (int16_t)(g_raw_fifo[i].data[5] << 8 | g_raw_fifo[i].data[4]);
            }

            if (xQueueSend(fifo_queue, &g_packet, 0) != pdPASS) {
                printf("[WARN] UDP queue full — dropped batch\n");
            }
            // printf("[BATCH] %d samples read in %.2f ms\n", FIFO_BATCH_SIZE, (t2-t1)/1000.0f);
        }
        vTaskDelay(1);
    }
}

// ===============================================
// UDP TRANSMISSION
// ===============================================
void transmission_task(void *pvParameters) {
    int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
    // int broadcast = 1;
    // setsockopt(sock, SOL_SOCKET, SO_BROADCAST, &broadcast, sizeof(broadcast));
    if (sock < 0) {
        printf("[UDP] Failed to create socket\n");
        vTaskDelete(NULL);
    }

    struct sockaddr_in dest = {
        .sin_addr.s_addr = inet_addr(UDP_TARGET_IP),
        .sin_family = AF_INET,
        .sin_port = htons(UDP_PORT)
    };

    fifo_packet_t pkt;

    printf("[UDP] Sending data to %s:%d\n", UDP_TARGET_IP, UDP_PORT);

    while (1) {
        if (xQueueReceive(fifo_queue, &pkt, pdMS_TO_TICKS(1000)) == pdPASS &&
            streaming_enabled && wifi_connected) {
            int sent = sendto(sock, &pkt, sizeof(pkt), 0, (struct sockaddr*)&dest, sizeof(dest));
            if (sent < 0) {
                printf("[UDP ERROR] sendto() failed: %d\n", errno);
            } else {
                // printf("[UDP] Sent %d bytes to %s\n", sent, UDP_TARGET_IP);
            }
        }
    }
}

// ===============================================
// TCP CONTROL SERVER (START / STOP / SET_FS)
// ===============================================
void remote_control_task(void *pvParameters) {
    stmdev_ctx_t *ctx = (stmdev_ctx_t *)pvParameters;

    int sock = socket(AF_INET, SOCK_STREAM, IPPROTO_IP);
    struct sockaddr_in addr = {
        .sin_family = AF_INET,
        .sin_port = htons(TCP_CONTROL_PORT),
        .sin_addr.s_addr = htonl(INADDR_ANY)
    };

    if (bind(sock, (struct sockaddr*)&addr, sizeof(addr)) < 0) {
        printf("[TCP] Failed to bind socket\n");
        close(sock);
        vTaskDelete(NULL);
    }
    listen(sock, 1);

    printf("[TCP] Control server listening on port %d\n", TCP_CONTROL_PORT);
    printf("   → Connect with: nc %s %d\n", STATIC_IP, TCP_CONTROL_PORT);
    printf("   → Commands: START | STOP | SET_FS 4\n");

    while (1) {
        int client = accept(sock, NULL, NULL);
        char buf[64] = {0};
        int len = recv(client, buf, sizeof(buf)-1, 0);

        if (len > 0) {
            buf[len] = 0;
            char *cmd = buf;
            // Skip leading whitespace
            while (*cmd && *cmd <= ' ') cmd++;

            // Remove trailing whitespace / newlines
            char *end = cmd + strlen(cmd) - 1;
            while (end >= cmd && (*end == '\n' || *end == '\r' || *end <= ' ')) {
                *end = '\0';
                end--;
            }
            if (end == cmd && *cmd <= ' ') {
                send(client, "Empty command\n", 14, 0);
                close(client);
                continue;
            }

            printf("[TCP ←] Received command: '%s'\n", cmd);

            if (strcmp(cmd, "START") == 0) {
                if (!wifi_connected) {
                    send(client, "ERROR: WiFi not connected\n", 26, 0);
                } else {
                    streaming_enabled = true;
                    send(client, "OK: Streaming started @26.7kHz\n", 31, 0);
                }
            }
            else if (strcmp(cmd, "STOP") == 0) {
                streaming_enabled = false;
                send(client, "OK: Stopped\n", 12, 0);
            }
            else if (strncmp(cmd, "SET_FS ", 7) == 0) {
                int fs = atoi(cmd + 7);
                iis3dwb_fs_xl_t new_fs;
                switch(fs) {
                    case 2:  new_fs = IIS3DWB_2g;  break;
                    case 4:  new_fs = IIS3DWB_4g;  break;
                    case 8:  new_fs = IIS3DWB_8g;  break;
                    case 16: new_fs = IIS3DWB_16g; break;
                    default: new_fs = 999;
                }
                if (new_fs == 999) {
                    send(client, "ERROR: Use 2,4,8,16\n", 20, 0);
                } else {
                    g_full_scale = new_fs;
                    iis3dwb_xl_full_scale_set(ctx, new_fs);
                    char resp[32];
                    snprintf(resp, sizeof(resp), "OK: Range set to ±%dg\n", fs);
                    send(client, resp, strlen(resp), 0);
                }
            }
            else {
                send(client, "Commands: START STOP SET_FS X\n", 30, 0);
            }
        }
        close(client);
    }
}

// ===============================================
// MAIN
// ===============================================
void app_main(void) {
    printf("\n=== IIS3DWB 26.7kHz WiFi Streamer — STATIC IP READY ===\n");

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
    gpio_set_level(LED_BUILTIN, 1);  // Start with LED off (inverted logic)
    printf("[LED] Initialized on GPIO %d\n", LED_BUILTIN);
    
    wifi_init();
    iis3dwb_spi_init();

    stmdev_ctx_t ctx = {
        .read_reg = platform_read,
        .write_reg = platform_write,
        .handle = &iis3dwb_spi
    };

    uint8_t whoami = 0;
    iis3dwb_device_id_get(&ctx, &whoami);
    if (whoami != 0x7B) {
        printf("ERROR: IIS3DWB not found! (0x%02X)\n", whoami);
        while(1) vTaskDelay(1000);
    }
    printf("[SENSOR] IIS3DWB detected (0x7B)\n");

    iis3dwb_configure(&ctx);

    fifo_queue = xQueueCreate(8, sizeof(fifo_packet_t));

    xTaskCreatePinnedToCore(sensor_task,        "Sensor",     8192,  &ctx, 5, NULL, 0);
    xTaskCreatePinnedToCore(transmission_task,  "UDP_Tx",    12288,  NULL, 4, NULL, 1);
    xTaskCreatePinnedToCore(remote_control_task,"TCP_Ctrl",   8192,  &ctx, 3, NULL, 1);
    xTaskCreatePinnedToCore(wifi_reconnect_task,"WiFiRecon",  4096,  NULL, 1, NULL, 0);

    while (1) {
        vTaskDelay(pdMS_TO_TICKS(10000));
    }
}