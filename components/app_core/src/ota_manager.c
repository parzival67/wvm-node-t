#include "ota_manager.h"
#include "esp_http_client.h"
#include "esp_log.h"
#include "mqtt_manager.h"
#include "esp_ota_ops.h"
#include "esp_partition.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include <string.h>
#include <stdlib.h>

static const char *TAG = "OTA_MGR";

static void ota_update_task(void *pvParameter) {
    char *url = (char *)pvParameter;
    ESP_LOGI(TAG, "Starting resilient OTA from URL: %s", url);

    // 1. Resolve target partition dynamically
    const esp_partition_t *update_partition = NULL;
    const esp_partition_t *running = esp_ota_get_running_partition();

    if (running != NULL) {
        update_partition = esp_ota_get_next_update_partition(running);
    }

    if (update_partition == NULL) {
        ESP_LOGW(TAG, "Standard partition lookup failed. Performing custom resolution...");
        
        // Manually find partitions in the table
        const esp_partition_t *ota_0 = esp_partition_find_first(ESP_PARTITION_TYPE_APP, ESP_PARTITION_SUBTYPE_APP_OTA_0, NULL);
        const esp_partition_t *ota_1 = esp_partition_find_first(ESP_PARTITION_TYPE_APP, ESP_PARTITION_SUBTYPE_APP_OTA_1, NULL);

        if (running != NULL) {
            // Determine active/passive slot by comparing starting address
            if (ota_0 && running->address == ota_0->address) {
                update_partition = ota_1;
            } else if (ota_1 && running->address == ota_1->address) {
                update_partition = ota_0;
            }
        }

        if (update_partition == NULL) {
            // Fallback default
            update_partition = ota_0 ? ota_0 : ota_1;
        }
    }

    if (update_partition == NULL) {
        ESP_LOGE(TAG, "No valid OTA partition found in partition table!");
        mqtt_manager_publish_ota_status("OTA_FAILED", 0);
        free(url);
        vTaskDelete(NULL);
        return;
    }

    ESP_LOGI(TAG, "Writing OTA to partition '%s' at offset 0x%lx", 
             update_partition->label, (unsigned long)update_partition->address);

    // 2. Configure HTTP Client
    esp_http_client_config_t config = {
        .url = url,
        .keep_alive_enable = true,
        .skip_cert_common_name_check = true,
    };

    esp_http_client_handle_t client = esp_http_client_init(&config);
    if (client == NULL) {
        ESP_LOGE(TAG, "Failed to initialize HTTP client");
        mqtt_manager_publish_ota_status("OTA_FAILED", 0);
        free(url);
        vTaskDelete(NULL);
        return;
    }

    esp_err_t err = esp_http_client_open(client, 0);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "Failed to open HTTP connection: %s", esp_err_to_name(err));
        esp_http_client_cleanup(client);
        mqtt_manager_publish_ota_status("OTA_FAILED", 0);
        free(url);
        vTaskDelete(NULL);
        return;
    }

    int content_length = esp_http_client_fetch_headers(client);
    if (content_length <= 0) {
        ESP_LOGW(TAG, "Content-Length not found or invalid");
    }

    // 3. Begin OTA flash process
    esp_ota_handle_t ota_handle = 0;
    err = esp_ota_begin(update_partition, OTA_SIZE_UNKNOWN, &ota_handle);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "esp_ota_begin failed: %s", esp_err_to_name(err));
        esp_http_client_cleanup(client);
        mqtt_manager_publish_ota_status("OTA_FAILED", 0);
        free(url);
        vTaskDelete(NULL);
        return;
    }

    // 4. Download and Write Loop
    char *ota_write_data = malloc(4096);
    if (ota_write_data == NULL) {
        ESP_LOGE(TAG, "Failed to allocate download buffer");
        esp_ota_abort(ota_handle);
        esp_http_client_cleanup(client);
        mqtt_manager_publish_ota_status("OTA_FAILED", 0);
        free(url);
        vTaskDelete(NULL);
        return;
    }

    int binary_file_len = 0;
    int last_progress = -1;
    mqtt_manager_publish_ota_status("OTA_UPDATING", 0);

    while (1) {
        int data_read = esp_http_client_read(client, ota_write_data, 4096);
        if (data_read < 0) {
            ESP_LOGE(TAG, "Error: SSL data read error");
            err = ESP_FAIL;
            break;
        } else if (data_read == 0) {
            // EOF or Connection closed
            break;
        }

        err = esp_ota_write(ota_handle, (const void *)ota_write_data, data_read);
        if (err != ESP_OK) {
            ESP_LOGE(TAG, "Error: Write to partition failed: %s", esp_err_to_name(err));
            break;
        }

        binary_file_len += data_read;
        if (content_length > 0) {
            int progress = (binary_file_len * 100) / content_length;
            if (progress != last_progress) {
                last_progress = progress;
                ESP_LOGI(TAG, "OTA Progress: %d%% (%d/%d)", progress, binary_file_len, content_length);
                mqtt_manager_publish_ota_status("OTA_UPDATING", progress);
            }
        } else {
            ESP_LOGI(TAG, "Written %d bytes", binary_file_len);
        }
    }

    free(ota_write_data);
    esp_http_client_cleanup(client);

    // 5. Complete OTA operation
    if (err == ESP_OK) {
        err = esp_ota_end(ota_handle);
        if (err == ESP_OK) {
            err = esp_ota_set_boot_partition(update_partition);
            if (err == ESP_OK) {
                ESP_LOGI(TAG, "OTA upgrade successful! Rebooting...");
                mqtt_manager_publish_ota_status("OTA_DONE", 100);
                vTaskDelay(pdMS_TO_TICKS(1000));
                esp_restart();
            } else {
                ESP_LOGE(TAG, "esp_ota_set_boot_partition failed! err=%s", esp_err_to_name(err));
                mqtt_manager_publish_ota_status("OTA_FAILED", last_progress >= 0 ? last_progress : 0);
            }
        } else {
            ESP_LOGE(TAG, "esp_ota_end failed! err=%s", esp_err_to_name(err));
            mqtt_manager_publish_ota_status("OTA_FAILED", last_progress >= 0 ? last_progress : 0);
        }
    } else {
        ESP_LOGE(TAG, "OTA Download failed");
        esp_ota_abort(ota_handle);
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
