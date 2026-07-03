#include "ota_manager.h"
#include "esp_http_client.h"
#include "esp_https_ota.h"
#include "esp_log.h"
#include "mqtt_manager.h"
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

    esp_https_ota_handle_t ota_handle = NULL;
    esp_err_t err = esp_https_ota_begin(&ota_config, &ota_handle);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "ESP HTTPS OTA Begin failed (err = %d)", err);
        mqtt_manager_publish_ota_status("OTA_FAILED", 0);
        free(url);
        vTaskDelete(NULL);
        return;
    }

    int image_len = esp_https_ota_get_image_size(ota_handle);
    int last_progress = -1;

    ESP_LOGI(TAG, "Image size: %d bytes", image_len);
    mqtt_manager_publish_ota_status("OTA_UPDATING", 0);

    while (1) {
        err = esp_https_ota_perform(ota_handle);
        if (err != ESP_ERR_HTTPS_OTA_IN_PROGRESS) {
            break;
        }
        int read_len = esp_https_ota_get_image_len_read(ota_handle);
        if (image_len > 0) {
            int progress = (read_len * 100) / image_len;
            if (progress != last_progress) {
                last_progress = progress;
                ESP_LOGI(TAG, "OTA Progress: %d%% (%d/%d)", progress, read_len, image_len);
                mqtt_manager_publish_ota_status("OTA_UPDATING", progress);
            }
        } else {
            ESP_LOGI(TAG, "OTA Read: %d bytes", read_len);
        }
    }

    if (err == ESP_OK) {
        err = esp_https_ota_finish(ota_handle);
        if (err == ESP_OK) {
            ESP_LOGI(TAG, "OTA upgrade successful! Rebooting...");
            mqtt_manager_publish_ota_status("OTA_DONE", 100);
            vTaskDelay(pdMS_TO_TICKS(1000));
            esp_restart();
        } else {
            ESP_LOGE(TAG, "OTA finish failed (err = %d)", err);
            mqtt_manager_publish_ota_status("OTA_FAILED", last_progress >= 0 ? last_progress : 0);
        }
    } else {
        ESP_LOGE(TAG, "OTA perform failed (err = %d)", err);
        esp_https_ota_abort(ota_handle);
        mqtt_manager_publish_ota_status("OTA_FAILED", last_progress >= 0 ? last_progress : 0);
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
