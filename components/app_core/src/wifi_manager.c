#include "wifi_manager.h"
#include "mqtt_manager.h"
#include "nvs_config.h"
#include "config_defaults.h"
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "driver/gpio.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include <string.h>
#include "lwip/inet.h"

static const char *TAG = "WIFI_MGR";
static volatile bool wifi_connected = false;
static esp_netif_t *sta_netif = NULL;

static int s_retry_num = 0;

static void event_handler(void *arg, esp_event_base_t event_base,
                          int32_t event_id, void *event_data) {
    if (event_base == WIFI_EVENT && event_id == WIFI_EVENT_STA_START) {
        ESP_LOGI(TAG, "WiFi station started, connecting to AP...");
        esp_wifi_connect();
    } else if (event_base == WIFI_EVENT && event_id == WIFI_EVENT_STA_DISCONNECTED) {
        wifi_event_sta_disconnected_t *evt = (wifi_event_sta_disconnected_t *)event_data;
        wifi_connected = false;
        gpio_set_level(LED_BUILTIN, 1); // Turn LED off (inverted logic)
        s_retry_num++;
        ESP_LOGW(TAG, "Disconnected (Reason: %d, retry count: %d)", evt->reason, s_retry_num);

        if (s_retry_num % 5 == 0) {
            static int profile_idx = 0;
            profile_idx = (profile_idx + 1) % 2;
            wifi_config_t wifi_config;
            memset(&wifi_config, 0, sizeof(wifi_config));
            wifi_config.sta.threshold.authmode = WIFI_AUTH_OPEN;
            wifi_config.sta.pmf_cfg.capable = true;

            if (profile_idx == 0) {
                strncpy((char *)wifi_config.sta.ssid, g_device_config.wifi_ssid, sizeof(wifi_config.sta.ssid) - 1);
                strncpy((char *)wifi_config.sta.password, g_device_config.wifi_pass, sizeof(wifi_config.sta.password) - 1);
                ESP_LOGW(TAG, "Switching to profile 1 (NVS): '%s'", (char *)wifi_config.sta.ssid);
            } else {
                strncpy((char *)wifi_config.sta.ssid, DEFAULT_WIFI_SSID, sizeof(wifi_config.sta.ssid) - 1);
                strncpy((char *)wifi_config.sta.password, DEFAULT_WIFI_PASSWORD, sizeof(wifi_config.sta.password) - 1);
                ESP_LOGW(TAG, "Switching to profile 2 (Defaults): '%s'", (char *)wifi_config.sta.ssid);
            }
            esp_wifi_set_config(WIFI_IF_STA, &wifi_config);
        }
    } else if (event_base == IP_EVENT && event_id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *event = (ip_event_got_ip_t *)event_data;
        wifi_connected = true;
        s_retry_num = 0;
        gpio_set_level(LED_BUILTIN, 0); // Turn LED on (inverted logic)
        ESP_LOGI(TAG, "CONNECTED! IP: " IPSTR, IP2STR(&event->ip_info.ip));

        char gw_str[32] = {0};
        esp_ip4addr_ntoa(&event->ip_info.gw, gw_str, sizeof(gw_str));

        // Subnet sanity check: connect to saved broker if on same subnet, or auto-detect gateway/beacon
        uint32_t sta_subnet = event->ip_info.ip.addr & event->ip_info.netmask.addr;
        char broker_host[64] = {0};
        const char *p = strstr(g_device_config.mqtt_broker_url, "://");
        if (p) p += 3; else p = g_device_config.mqtt_broker_url;
        const char *c = strchr(p, ':');
        if (c) {
            size_t hlen = c - p;
            if (hlen < sizeof(broker_host)) strncpy(broker_host, p, hlen);
        } else {
            strncpy(broker_host, p, sizeof(broker_host) - 1);
        }
        uint32_t broker_ip = inet_addr(broker_host);
        bool broker_in_subnet = (broker_ip != INADDR_NONE && (broker_ip & event->ip_info.netmask.addr) == sta_subnet);

        if (broker_in_subnet) {
            ESP_LOGI(TAG, "Saved broker %s is in local subnet. Connecting...", broker_host);
            mqtt_manager_on_ip_acquired();
        } else {
            // Broker is outside subnet. Check if gateway is a known Hotspot AP (10.42.0.1 or 192.168.137.1)
            uint32_t gw_addr = event->ip_info.gw.addr;
            if (gw_addr == inet_addr("10.42.0.1") || gw_addr == inet_addr("192.168.137.1")) {
                ESP_LOGI(TAG, "Hotspot AP detected (GW: %s). Auto-configuring broker & UDP target...", gw_str);
                strncpy(g_device_config.udp_target_ip, gw_str, sizeof(g_device_config.udp_target_ip) - 1);
                nvs_config_save(&g_device_config);
                mqtt_manager_update_broker(gw_str);
            } else {
                // Connected to router/LAN network: gateway is a router, not the broker.
                // Wait for discovery beacon (WVM_BROKER:<ip>) on UDP port 12344
                ESP_LOGI(TAG, "Connected to network (GW: %s). Waiting for WVM Aggregator beacon on port 12344...", gw_str);
            }
        }
    }
}

static void wifi_reconnect_task(void *pvParameters) {
    while (1) {
        if (!wifi_connected) {
            // Blink LED while searching / connecting
            gpio_set_level(LED_BUILTIN, 0);
            vTaskDelay(pdMS_TO_TICKS(400));
            gpio_set_level(LED_BUILTIN, 1);
            vTaskDelay(pdMS_TO_TICKS(400));

            // Clean reconnection attempt without blocking system event loop
            if (!wifi_connected) {
                esp_wifi_connect();
                vTaskDelay(pdMS_TO_TICKS(1200));
            }
        } else {
            // Solid ON when connected, yielding CPU
            gpio_set_level(LED_BUILTIN, 0);
            vTaskDelay(pdMS_TO_TICKS(2000));
        }
    }
}

void wifi_manager_init(void) {
    esp_log_level_set("wifi", ESP_LOG_ERROR);
    
    // Initialize LED GPIO
    gpio_config_t io_conf = {
        .pin_bit_mask = (1ULL << LED_BUILTIN),
        .mode = GPIO_MODE_OUTPUT,
        .pull_up_en = GPIO_PULLUP_DISABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type = GPIO_INTR_DISABLE,
    };
    gpio_config(&io_conf);
    gpio_set_level(LED_BUILTIN, 1); // Start with LED off
    
    // Networking
    ESP_ERROR_CHECK(esp_netif_init());
    esp_err_t err = esp_event_loop_create_default();
    if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) {
        ESP_ERROR_CHECK(err);
    }
    sta_netif = esp_netif_create_default_wifi_sta();
 
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    cfg.static_tx_buf_num = 32;
    cfg.dynamic_tx_buf_num = 64;
    cfg.cache_tx_buf_num = 64;
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
 
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID,
                                               &event_handler, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP,
                                               &event_handler, NULL));
 
    wifi_config_t wifi_config = {
        .sta = {
            .threshold.authmode = WIFI_AUTH_OPEN,
            .pmf_cfg = {
                .capable = true,
                .required = false
            },
        },
    };
    strncpy((char *)wifi_config.sta.ssid, g_device_config.wifi_ssid, sizeof(wifi_config.sta.ssid) - 1);
    strncpy((char *)wifi_config.sta.password, g_device_config.wifi_pass, sizeof(wifi_config.sta.password) - 1);
    ESP_LOGI(TAG, "Connecting to SSID: '%s'", (char *)wifi_config.sta.ssid);
 
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wifi_config));

    if (g_device_config.use_static_ip) {
        esp_netif_ip_info_t ip_info;
        esp_netif_str_to_ip4(g_device_config.static_ip, &ip_info.ip);
        esp_netif_str_to_ip4(g_device_config.gateway_ip, &ip_info.gw);
        esp_netif_str_to_ip4(g_device_config.netmask, &ip_info.netmask);

        ESP_ERROR_CHECK(esp_netif_dhcpc_stop(sta_netif)); // Disable DHCP
        ESP_ERROR_CHECK(esp_netif_set_ip_info(sta_netif, &ip_info));

        // Set DNS
        esp_netif_dns_info_t dns;
        esp_netif_str_to_ip4(g_device_config.gateway_ip, &dns.ip.u_addr.ip4);
        dns.ip.type = ESP_IPADDR_TYPE_V4;
        esp_netif_set_dns_info(sta_netif, ESP_NETIF_DNS_MAIN, &dns);
        
        ESP_LOGI(TAG, "Configured static IP %s", g_device_config.static_ip);
    } else {
        ESP_LOGI(TAG, "Configured dynamic DHCP IP");
    }

    // High-performance 802.11b/g/n mode (must be called before esp_wifi_start)
    esp_wifi_set_protocol(WIFI_IF_STA, WIFI_PROTOCOL_11B | WIFI_PROTOCOL_11G | WIFI_PROTOCOL_11N);

    ESP_ERROR_CHECK(esp_wifi_start());
    esp_wifi_set_ps(WIFI_PS_NONE);

    // Linear max TX power (80 = 20.0 dBm) to prevent PA saturation / RF clipping
    esp_wifi_set_max_tx_power(80);

    xTaskCreate(wifi_reconnect_task, "WiFiRecon", 4096, NULL, 1, NULL);
}

bool wifi_manager_is_connected(void) {
    return wifi_connected;
}

int wifi_manager_get_rssi(void) {
    if (!wifi_connected) {
        return -127;
    }
    wifi_ap_record_t info;
    if (esp_wifi_sta_get_ap_info(&info) == ESP_OK) {
        return info.rssi;
    }
    return -127;
}

void wifi_manager_set_power_save(bool enable) {
    esp_wifi_set_ps(enable ? WIFI_PS_MIN_MODEM : WIFI_PS_NONE);
}

esp_err_t wifi_manager_get_ip_str(char *ip_str, size_t max_len) {
    if (!wifi_connected || sta_netif == NULL) {
        if (max_len > 0) {
            strncpy(ip_str, "0.0.0.0", max_len - 1);
            ip_str[max_len - 1] = '\0';
        }
        return ESP_ERR_INVALID_STATE;
    }
    esp_netif_ip_info_t ip_info;
    esp_err_t err = esp_netif_get_ip_info(sta_netif, &ip_info);
    if (err == ESP_OK) {
        esp_ip4addr_ntoa(&ip_info.ip, ip_str, max_len);
    } else {
        if (max_len > 0) {
            strncpy(ip_str, "0.0.0.0", max_len - 1);
            ip_str[max_len - 1] = '\0';
        }
    }
    return err;
}

esp_netif_t *wifi_manager_get_netif(void) {
    return sta_netif;
}
