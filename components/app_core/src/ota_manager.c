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
static volatile bool s_ota_running = false;

bool ota_manager_is_running(void) {
    return s_ota_running;
}

static void ota_update_task(void *pvParameter) {
    char *url = (char *)pvParameter;
    s_ota_running = true;
    ESP_LOGI(TAG, "Starting resilient OTA from URL: %s", url);

    // 1. Resolve target partition dynamically
    const esp_partition_t *update_partition = esp_ota_get_next_update_partition(NULL);

    if (update_partition == NULL) {
        ESP_LOGW(TAG, "Standard esp_ota_get_next_update_partition(NULL) failed. Resolving manually...");
        const esp_partition_t *running = esp_ota_get_running_partition();
        const esp_partition_t *ota_0 = esp_partition_find_first(ESP_PARTITION_TYPE_APP, ESP_PARTITION_SUBTYPE_APP_OTA_0, NULL);
        const esp_partition_t *ota_1 = esp_partition_find_first(ESP_PARTITION_TYPE_APP, ESP_PARTITION_SUBTYPE_APP_OTA_1, NULL);

        if (running != NULL) {
            if (ota_0 && running->address == ota_0->address) {
                update_partition = ota_1;
            } else if (ota_1 && running->address == ota_1->address) {
                update_partition = ota_0;
            }
        }
        if (update_partition == NULL) {
            update_partition = ota_0 ? ota_0 : ota_1;
        }
    }

    if (update_partition == NULL) {
        ESP_LOGE(TAG, "No valid OTA partition found in partition table!");
        mqtt_manager_publish_ota_status("OTA_FAILED", 0);
        s_ota_running = false;
        free(url);
        vTaskDelete(NULL);
        return;
    }

    ESP_LOGI(TAG, "Writing OTA to partition '%s' at offset 0x%lx (size: 0x%lx)", 
             update_partition->label, (unsigned long)update_partition->address, (unsigned long)update_partition->size);

    // 2. Configure HTTP Client with proper timeout and buffer size
    // Note: keep_alive_enable is false to ensure clean TCP FIN on EOF
    esp_http_client_config_t config = {
        .url = url,
        .timeout_ms = 15000,
        .buffer_size = 4096,
        .buffer_size_tx = 1024,
        .keep_alive_enable = false,
        .skip_cert_common_name_check = true,
    };

    esp_http_client_handle_t client = esp_http_client_init(&config);
    if (client == NULL) {
        ESP_LOGE(TAG, "Failed to initialize HTTP client");
        mqtt_manager_publish_ota_status("OTA_FAILED", 0);
        s_ota_running = false;
        free(url);
        vTaskDelete(NULL);
        return;
    }

    esp_err_t err = esp_http_client_open(client, 0);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "Failed to open HTTP connection: %s", esp_err_to_name(err));
        esp_http_client_cleanup(client);
        mqtt_manager_publish_ota_status("OTA_FAILED", 0);
        s_ota_running = false;
        free(url);
        vTaskDelete(NULL);
        return;
    }

    int content_length = esp_http_client_fetch_headers(client);
    int status_code = esp_http_client_get_status_code(client);
    ESP_LOGI(TAG, "HTTP response status code: %d, content-length: %d", status_code, content_length);

    if (status_code != 200) {
        ESP_LOGE(TAG, "HTTP GET failed! Server returned status code %d (expected 200)", status_code);
        esp_http_client_cleanup(client);
        mqtt_manager_publish_ota_status("OTA_FAILED", 0);
        s_ota_running = false;
        free(url);
        vTaskDelete(NULL);
        return;
    }

    // 3. Begin OTA flash process
    esp_ota_handle_t ota_handle = 0;
    err = esp_ota_begin(update_partition, OTA_SIZE_UNKNOWN, &ota_handle);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "esp_ota_begin failed: %s", esp_err_to_name(err));
        esp_http_client_cleanup(client);
        mqtt_manager_publish_ota_status("OTA_FAILED", 0);
        s_ota_running = false;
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
        s_ota_running = false;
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
            if (data_read == -ESP_ERR_HTTP_EAGAIN) {
                vTaskDelay(pdMS_TO_TICKS(10));
                continue;
            }
            ESP_LOGE(TAG, "Error: HTTP read error (%d)", data_read);
            err = ESP_FAIL;
            break;
        } else if (data_read == 0) {
            ESP_LOGI(TAG, "Connection closed / EOF reached");
            break;
        }

        // Validate image magic byte on first received chunk (0xE9 is ESP_IMAGE_HEADER_MAGIC)
        if (binary_file_len == 0 && data_read > 0) {
            if ((uint8_t)ota_write_data[0] != 0xE9) {
                ESP_LOGE(TAG, "Invalid binary header magic byte 0x%02X (expected 0xE9). Aborting.", (uint8_t)ota_write_data[0]);
                err = ESP_FAIL;
                break;
            }
        }

        err = esp_ota_write(ota_handle, (const void *)ota_write_data, data_read);
        if (err != ESP_OK) {
            ESP_LOGE(TAG, "Error: Write to partition failed: %s", esp_err_to_name(err));
            break;
        }

        binary_file_len += data_read;
        if (content_length > 0) {
            int progress = (binary_file_len * 100) / content_length;
            if (progress - last_progress >= 5 || progress >= 100) {
                last_progress = progress;
                ESP_LOGI(TAG, "OTA Progress: %d%% (%d/%d)", progress, binary_file_len, content_length);
                mqtt_manager_publish_ota_status("OTA_UPDATING", progress);
            }

            // CRITICAL: Stop reading as soon as all bytes are received to prevent keep-alive hang
            if (binary_file_len >= content_length) {
                ESP_LOGI(TAG, "All %d content bytes received successfully", binary_file_len);
                break;
            }
        } else {
            ESP_LOGI(TAG, "Written %d bytes", binary_file_len);
        }

        if (esp_http_client_is_complete_data_received(client)) {
            ESP_LOGI(TAG, "Complete data received according to HTTP client");
            break;
        }

        // Yield CPU briefly to allow WiFi/LwIP and FreeRTOS tasks to process cleanly
        vTaskDelay(pdMS_TO_TICKS(2));
    }

    free(ota_write_data);
    esp_http_client_cleanup(client);

    // 5. Complete OTA operation
    if (err == ESP_OK && binary_file_len > 0) {
        err = esp_ota_end(ota_handle);
        if (err == ESP_OK) {
            err = esp_ota_set_boot_partition(update_partition);
            if (err == ESP_OK) {
                ESP_LOGI(TAG, "OTA upgrade successful! Written %d bytes. Rebooting...", binary_file_len);
                mqtt_manager_publish_ota_status("OTA_DONE", 100);
                vTaskDelay(pdMS_TO_TICKS(1500));
                esp_restart();
            } else {
                ESP_LOGE(TAG, "esp_ota_set_boot_partition failed! err=%s", esp_err_to_name(err));
                mqtt_manager_publish_ota_status("OTA_FAILED", last_progress >= 0 ? last_progress : 0);
            }
        } else {
            ESP_LOGE(TAG, "esp_ota_end validation failed! err=%s", esp_err_to_name(err));
            mqtt_manager_publish_ota_status("OTA_FAILED", last_progress >= 0 ? last_progress : 0);
        }
    } else {
        ESP_LOGE(TAG, "OTA Download failed (err=%s, bytes_read=%d)", esp_err_to_name(err), binary_file_len);
        esp_ota_abort(ota_handle);
        mqtt_manager_publish_ota_status("OTA_FAILED", last_progress >= 0 ? last_progress : 0);
    }

    s_ota_running = false;
    free(url);
    vTaskDelete(NULL);
}

void ota_manager_start(const char *url) {
    if (s_ota_running) {
        ESP_LOGW(TAG, "OTA task is already running, ignoring duplicate request");
        return;
    }
    char *ota_url = strdup(url);
    if (ota_url == NULL) {
        ESP_LOGE(TAG, "Out of memory allocating URL copy");
        return;
    }
    if (xTaskCreate(ota_update_task, "ota_task", 10240, ota_url, 5, NULL) != pdPASS) {
        free(ota_url);
        ESP_LOGE(TAG, "Failed to create OTA task");
    }
}
