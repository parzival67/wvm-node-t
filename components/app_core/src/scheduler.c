#include "scheduler.h"
#include "nvs_config.h"
#include "device_manager.h"
#include "wifi_manager.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static const char *TAG = "SCHEDULER";

static void scheduler_task(void *pvParameters) {
    // Give wifi some time to connect initially
    vTaskDelay(pdMS_TO_TICKS(10000));

    while (1) {
        uint32_t interval = g_device_config.measurement_interval_sec;
        uint32_t duration = g_device_config.stream_duration_sec;

        if (interval > 0 && duration > 0) {
            ESP_LOGI(TAG, "Periodic measurement scheduled: streaming for %lu s every %lu s", (unsigned long)duration, (unsigned long)interval);
            
            // Wait for interval
            vTaskDelay(pdMS_TO_TICKS(interval * 1000));
            
            // Wait for wifi connection to be ready before starting
            while (!wifi_manager_is_connected()) {
                vTaskDelay(pdMS_TO_TICKS(1000));
            }

            // Start streaming
            ESP_LOGI(TAG, "Triggering scheduled measurement stream");
            device_manager_start_streaming(g_device_config.udp_target_ip, g_device_config.udp_port);

            // Keep streaming for duration
            vTaskDelay(pdMS_TO_TICKS(duration * 1000));

            // Stop streaming
            ESP_LOGI(TAG, "Scheduled measurement duration complete, stopping");
            device_manager_stop_streaming();
        } else {
            // Check again in 5 seconds
            vTaskDelay(pdMS_TO_TICKS(5000));
        }
    }
}

void scheduler_init(void) {
    // Disabled to prevent automatic scheduled streaming from starting/stopping devices without user commands (e.g., due to cached NVS settings).
    // If periodic measurements are needed in the future, uncomment the line below.
    // xTaskCreate(scheduler_task, "Scheduler", 4096, NULL, 3, NULL);
    ESP_LOGI(TAG, "Scheduler subsystem initialized (periodic task disabled)");
}
