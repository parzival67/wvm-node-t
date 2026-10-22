#include "device_manager.h"
#include "nvs_config.h"
#include "config_defaults.h"
#include "wifi_manager.h"
#include "acquisition.h"
#include "esp_pm.h"
#include "esp_timer.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static const char *TAG = "DEV_MGR";
static volatile device_state_t current_state = DEVICE_STATE_IDLE;

static void power_management_init(void) {
    esp_pm_config_t pm_config = {
        .max_freq_mhz = 240,
        .min_freq_mhz = 240, // Full 240 MHz processing capacity locked (no frequency throttling or clock jitter)
        .light_sleep_enable = false,
    };
    esp_err_t err = esp_pm_configure(&pm_config);
    if (err == ESP_OK) {
        ESP_LOGI(TAG, "Full capacity CPU configured (240 MHz locked, light sleep disabled)");
    } else {
        ESP_LOGW(TAG, "Could not configure PM (err=%d)", err);
    }
}

static void idle_monitor_task(void *pvParameters) {
    while (1) {
        if (current_state == DEVICE_STATE_STREAMING && g_device_config.idle_timeout_sec > 0) {
            uint64_t now = esp_timer_get_time();
            uint64_t idle_us = now - acquisition_get_last_activity_us();
            if (idle_us > (uint64_t)g_device_config.idle_timeout_sec * 1000000ULL) {
                ESP_LOGI(TAG, "No activity for %lu seconds -> Stopping streaming", (unsigned long)g_device_config.idle_timeout_sec);
                device_manager_stop_streaming();
            }
        }
        vTaskDelay(pdMS_TO_TICKS(5000));
    }
}

void device_manager_init(void) {
    current_state = DEVICE_STATE_IDLE;

    // Enable CPU PM
    power_management_init();
    
    // Keep WiFi active without modem-sleep to prevent mobile hotspot inactivity dropouts
    wifi_manager_set_power_save(false);
    
    xTaskCreate(idle_monitor_task, "IdleMon", 4096, NULL, 2, NULL);
    ESP_LOGI(TAG, "Device manager initialized in IDLE state");
}

device_state_t device_manager_get_state(void) {
    return current_state;
}

const char* device_manager_get_state_string(void) {
    return (current_state == DEVICE_STATE_STREAMING) ? "STREAMING" : "IDLE";
}

void device_manager_start_streaming(const char *target_ip, uint16_t target_port) {
    if (current_state == DEVICE_STATE_STREAMING) {
        return;
    }
    
    // Disable WiFi power save during streaming for max throughput
    wifi_manager_set_power_save(false);
    
    acquisition_start_streaming(target_ip, target_port);
    current_state = DEVICE_STATE_STREAMING;
    ESP_LOGI(TAG, "State transitioned to STREAMING");
}

void device_manager_stop_streaming(void) {
    if (current_state == DEVICE_STATE_IDLE) {
        return;
    }
    
    acquisition_stop_streaming();
    current_state = DEVICE_STATE_IDLE;
    
    // Keep WiFi power save disabled for reliable hotspot responsiveness
    wifi_manager_set_power_save(false);
    
    ESP_LOGI(TAG, "State transitioned to IDLE");
}
