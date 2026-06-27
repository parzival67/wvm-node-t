#include "ota_manager.h"
#include "esp_http_client.h"
#include "esp_https_ota.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include <string.h>

static const char *TAG = "OTA_MGR";

static void ota_update_task(void *pvParameter) {
    char *url = (char *)pvParameter;
    ESP_LOGI(TAG, "Starting OTA from URL: %s", url);

    esp_http_client_config_t config = {
        .url = url,
        .skip_cert_common_name_check = true,
    };

    esp_https_ota_config_t ota_config = {
        .http_config = &config,
    };

    esp_err_t ret = esp_https_ota(&ota_config);
    if (ret == ESP_OK) {
        ESP_LOGI(TAG, "OTA upgrade successful! Rebooting...");
        vTaskDelay(pdMS_TO_TICKS(1000));
        esp_restart();
    } else {
        ESP_LOGE(TAG, "OTA upgrade failed (err = %d)", ret);
    }

    free(url);
    vTaskDelete(NULL);
}

void ota_manager_start(const char *url) {
    char *ota_url = strdup(url);
    if (ota_url == NULL) {
        ESP_LOGE(TAG, "Out of memory allocating URL copy");
        return;
    }
    if (xTaskCreate(ota_update_task, "ota_task", 8192, ota_url, 5, NULL) != pdPASS) {
        free(ota_url);
        ESP_LOGE(TAG, "Failed to create OTA task");
    }
}
