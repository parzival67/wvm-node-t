#include "nvs_flash.h"
#include "esp_log.h"
#include "esp_event.h"
#include "nvs_config.h"
#include "wifi_manager.h"
#include "mqtt_manager.h"
#include "acquisition.h"
#include "device_manager.h"
#include "scheduler.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_ota_ops.h"
#include <string.h>

static const char *TAG = "MAIN";

void app_main(void) {
    ESP_LOGI(TAG, "=== WVM Node - Modular Vibration Monitor ===");

    // 1. Initialize NVS (used for config and calibration)
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ret = nvs_flash_init();
    }
    ESP_ERROR_CHECK(ret);

    // 2. Load system configurations
    nvs_config_load();

    // Reset stale 192.168.68.x broker config in NVS if present
    if (strstr(g_device_config.mqtt_broker_url, "192.168.68.") != NULL ||
        strstr(g_device_config.udp_target_ip, "192.168.68.") != NULL) {
        ESP_LOGI(TAG, "Migrating network configuration to 192.168.137.1...");
        strncpy(g_device_config.mqtt_broker_url, "mqtt://192.168.137.1:1883", sizeof(g_device_config.mqtt_broker_url) - 1);
        strncpy(g_device_config.udp_target_ip, "192.168.137.1", sizeof(g_device_config.udp_target_ip) - 1);
        nvs_config_save(&g_device_config);
    }
    // Continuous streaming without premature idle timeout
    g_device_config.idle_timeout_sec = 0;

    // Cancel rollback immediately upon valid boot
    esp_ota_mark_app_valid_cancel_rollback();

    // 3. Initialize WiFi Manager
    wifi_manager_init();

    // 4. Initialize MQTT Manager
    mqtt_manager_init();

    // 5. Initialize Acquisition Engine (Sensor + UDP streaming)
    acquisition_init();

    // 6. Initialize Device Manager (Power & state orchestrator)
    device_manager_init();

    // 7. Initialize Scheduler
    scheduler_init();

    ESP_LOGI(TAG, "System successfully initialized. Node: %s", g_device_config.machine_id);

    // Enter idle loop
    while (1) {
        vTaskDelay(pdMS_TO_TICKS(30000));
    }
}