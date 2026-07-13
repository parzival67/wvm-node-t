#include "acquisition.h"
#include "nvs_config.h"
#include "config_defaults.h"
#include "wifi_manager.h"
#include "driver/gpio.h"
#include "driver/spi_master.h"
#include "iis3dwb_port.h"
#include "iis3dwb_reg.h"
#include "lwip/sockets.h"
#include "nvs.h"
#include "esp_timer.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"
#include <string.h>
#include <math.h>

static const char *TAG = "ACQUISITION";

// Global handle used by the driver port
spi_device_handle_t iis3dwb_spi;
static stmdev_ctx_t dev_ctx;
static QueueHandle_t fifo_queue = NULL;
static TaskHandle_t sensor_task_handle = NULL;

static volatile bool streaming_enabled = false;
static iis3dwb_fs_xl_t g_full_scale = IIS3DWB_4g;
static volatile acq_axis_t g_selected_axis = ACQ_AXIS_X;
static volatile uint32_t g_fifo_overrun_count = 0;
static volatile uint64_t g_last_activity_us = 0;

// UDP socket and configuration
static int udp_sock = -1;
static struct sockaddr_in g_udp_dest;

// Calibration state
#define NVS_CAL_NAMESPACE "iis3dwb_cal"
static bool g_calibration_active = false;
static float g_cal_offset_x_mg = 0;
static float g_cal_offset_y_mg = 0;
static float g_cal_offset_z_mg = 0;

// Constants from original code
#define ST_MIN_MG 800.0f  // AN5444: minimum acceptable delta
#define ST_MAX_MG 3200.0f // AN5444: maximum acceptable delta
#define ST_SAMPLES_DISCARD 10
#define ST_SAMPLES_AVERAGE 5
#define CAL_SAMPLES_DISCARD 20
#define CAL_SAMPLES_AVERAGE 50
#define FIFO_BATCH_SIZE 256

typedef struct __attribute__((packed)) {
  uint32_t seq;
  int16_t data[1024];
  uint16_t full_scale_g;    // Active FS range sent to GUI (2, 4, 8, or 16)
  uint64_t timestamp_us;
  uint8_t axis;
} fifo_packet_t;

static iis3dwb_fifo_out_raw_t g_raw_fifo[FIFO_BATCH_SIZE];

// Forward declarations of local utilities
static void iis3dwb_configure(stmdev_ctx_t *ctx);
static void sensor_power_down(stmdev_ctx_t *ctx);
static void apply_offset_registers(stmdev_ctx_t *ctx, float x_mg, float y_mg, float z_mg);
static void nvs_save_calibration(float x, float y, float z);
static bool nvs_load_calibration(float *x, float *y, float *z);
static void nvs_save_full_scale(uint8_t fs_g);
static uint8_t nvs_load_full_scale(void);
static int fs_to_int(iis3dwb_fs_xl_t fs);

void acquisition_init(void) {
    // 1. Initialize SPI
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

    platform_spi_init();

    dev_ctx.read_reg = platform_read;
    dev_ctx.write_reg = platform_write;
    dev_ctx.handle = &iis3dwb_spi;

    // Detect device
    uint8_t whoami = 0;
    iis3dwb_device_id_get(&dev_ctx, &whoami);
    if (whoami != 0x7B) {
        ESP_LOGE(TAG, "IIS3DWB not found! (0x%02X)", whoami);
        while (1) vTaskDelay(1000);
    }
    ESP_LOGI(TAG, "IIS3DWB detected (0x7B)");

    // Configure sensor but keep powered down until start
    iis3dwb_configure(&dev_ctx);
    sensor_power_down(&dev_ctx);

    // Load calibration
    float cx, cy, cz;
    if (nvs_load_calibration(&cx, &cy, &cz)) {
        apply_offset_registers(&dev_ctx, cx, cy, cz);
        g_calibration_active = true;
        g_cal_offset_x_mg = cx;
        g_cal_offset_y_mg = cy;
        g_cal_offset_z_mg = cz;
        ESP_LOGI(TAG, "Loaded calibration: X=%.1f Y=%.1f Z=%.1f mg", cx, cy, cz);
    } else {
        ESP_LOGI(TAG, "No saved calibration found");
    }

    // Load persisted full-scale setting (default ±4g if not saved)
    uint8_t saved_fs = nvs_load_full_scale();
    acquisition_set_full_scale(saved_fs);
    ESP_LOGI(TAG, "Loaded full-scale: +/-%dg", saved_fs);

    g_last_activity_us = esp_timer_get_time();
    fifo_queue = xQueueCreate(32, sizeof(fifo_packet_t));

    // Start background FreeRTOS tasks
    extern void sensor_task(void *pvParameters);
    extern void transmission_task(void *pvParameters);
    xTaskCreatePinnedToCore(sensor_task, "Sensor", 8192, &dev_ctx, 5, &sensor_task_handle, 0);
    xTaskCreatePinnedToCore(transmission_task, "UDP_Tx", 12288, NULL, 4, NULL, 1);
}

void acquisition_start_streaming(const char *target_ip, uint16_t target_port) {
    if (streaming_enabled) {
        return;
    }

    // Set destination
    g_udp_dest.sin_family = AF_INET;
    g_udp_dest.sin_port = htons(target_port);
    g_udp_dest.sin_addr.s_addr = inet_addr(target_ip);

    // Open socket if closed
    if (udp_sock < 0) {
        udp_sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
        if (udp_sock < 0) {
            ESP_LOGE(TAG, "Failed to create UDP socket!");
        } else {
            int sndbuf = 32768;
            setsockopt(udp_sock, SOL_SOCKET, SO_SNDBUF, &sndbuf, sizeof(sndbuf));
            ESP_LOGI(TAG, "Created UDP socket: fd=%d", udp_sock);
        }
    }

    // Configure sensor ODR and batch settings first
    iis3dwb_fifo_mode_set(&dev_ctx, IIS3DWB_BYPASS_MODE);
    vTaskDelay(pdMS_TO_TICKS(5));
    iis3dwb_xl_data_rate_set(&dev_ctx, IIS3DWB_XL_ODR_26k7Hz);
    iis3dwb_fifo_xl_batch_set(&dev_ctx, IIS3DWB_XL_BATCHED_AT_26k7Hz);
    vTaskDelay(pdMS_TO_TICKS(5));

    // Enable streaming flags first
    g_last_activity_us = esp_timer_get_time();
    streaming_enabled = true;

    // Wake up sensor_task instantly before FIFO starts filling
    if (sensor_task_handle != NULL) {
        xTaskNotifyGive(sensor_task_handle);
    }

    // Finally, start FIFO stream mode (sensor starts filling FIFO)
    iis3dwb_fifo_mode_set(&dev_ctx, IIS3DWB_STREAM_MODE);

    ESP_LOGI(TAG, "Acquisition started, streaming raw UDP to %s:%d", target_ip, target_port);
}

void acquisition_stop_streaming(void) {
    if (!streaming_enabled) {
        return;
    }
    streaming_enabled = false;
    sensor_power_down(&dev_ctx);
    ESP_LOGI(TAG, "Acquisition stopped.");
}

bool acquisition_is_streaming(void) {
    return streaming_enabled;
}

void acquisition_set_full_scale(uint8_t fs_g) {
    switch (fs_g) {
        case 2:  g_full_scale = IIS3DWB_2g;  break;
        case 4:  g_full_scale = IIS3DWB_4g;  break;
        case 8:  g_full_scale = IIS3DWB_8g;  break;
        case 16: g_full_scale = IIS3DWB_16g; break;
        default:
            ESP_LOGE(TAG, "Invalid range: %d, fallback to 4g", fs_g);
            g_full_scale = IIS3DWB_4g;
            fs_g = 4;
            break;
    }
    iis3dwb_xl_full_scale_set(&dev_ctx, g_full_scale);
    nvs_save_full_scale(fs_g);
    ESP_LOGI(TAG, "Full scale set to: %dg", fs_to_int(g_full_scale));
}

uint8_t acquisition_get_full_scale(void) {
    return fs_to_int(g_full_scale);
}

void acquisition_set_axis(acq_axis_t axis) {
    g_selected_axis = axis;
    ESP_LOGI(TAG, "Acquisition axis changed to: %c", acquisition_get_axis_char());
}

char acquisition_get_axis_char(void) {
    switch (g_selected_axis) {
        case ACQ_AXIS_X: return 'X';
        case ACQ_AXIS_Y: return 'Y';
        case ACQ_AXIS_Z: return 'Z';
    }
    return 'X';
}

uint32_t acquisition_get_overrun_count(void) {
    return g_fifo_overrun_count;
}

uint64_t acquisition_get_last_activity_us(void) {
    return g_last_activity_us;
}

acq_self_test_result_t acquisition_perform_self_test(void) {
    acq_self_test_result_t result = {.passed = false};
    int16_t raw[3];
    float baseline[3] = {0}, stimulated[3] = {0};

    // Step 1: Configure for self-test (FS = ±4g, ODR = 26.7kHz, BDU = 1)
    iis3dwb_xl_full_scale_set(&dev_ctx, IIS3DWB_4g);
    iis3dwb_block_data_update_set(&dev_ctx, 1);
    iis3dwb_xl_self_test_set(&dev_ctx, IIS3DWB_XL_ST_DISABLE);
    iis3dwb_xl_data_rate_set(&dev_ctx, IIS3DWB_XL_ODR_26k7Hz);

    vTaskDelay(pdMS_TO_TICKS(100));

    // Discard and average baseline
    for (int i = 0; i < ST_SAMPLES_DISCARD; i++) {
        uint8_t drdy = 0;
        do { iis3dwb_xl_flag_data_ready_get(&dev_ctx, &drdy); } while (!drdy);
        iis3dwb_acceleration_raw_get(&dev_ctx, raw);
    }
    for (int i = 0; i < ST_SAMPLES_AVERAGE; i++) {
        uint8_t drdy = 0;
        do { iis3dwb_xl_flag_data_ready_get(&dev_ctx, &drdy); } while (!drdy);
        iis3dwb_acceleration_raw_get(&dev_ctx, raw);
        baseline[0] += iis3dwb_from_fs4g_to_mg(raw[0]);
        baseline[1] += iis3dwb_from_fs4g_to_mg(raw[1]);
        baseline[2] += iis3dwb_from_fs4g_to_mg(raw[2]);
    }
    for (int i = 0; i < 3; i++) baseline[i] /= ST_SAMPLES_AVERAGE;

    // Enable positive self-test
    iis3dwb_xl_self_test_set(&dev_ctx, IIS3DWB_XL_ST_POSITIVE);
    vTaskDelay(pdMS_TO_TICKS(100));

    // Discard and average stimulated
    for (int i = 0; i < ST_SAMPLES_DISCARD; i++) {
        uint8_t drdy = 0;
        do { iis3dwb_xl_flag_data_ready_get(&dev_ctx, &drdy); } while (!drdy);
        iis3dwb_acceleration_raw_get(&dev_ctx, raw);
    }
    for (int i = 0; i < ST_SAMPLES_AVERAGE; i++) {
        uint8_t drdy = 0;
        do { iis3dwb_xl_flag_data_ready_get(&dev_ctx, &drdy); } while (!drdy);
        iis3dwb_acceleration_raw_get(&dev_ctx, raw);
        stimulated[0] += iis3dwb_from_fs4g_to_mg(raw[0]);
        stimulated[1] += iis3dwb_from_fs4g_to_mg(raw[1]);
        stimulated[2] += iis3dwb_from_fs4g_to_mg(raw[2]);
    }
    for (int i = 0; i < 3; i++) stimulated[i] /= ST_SAMPLES_AVERAGE;

    result.delta_x_mg = fabsf(stimulated[0] - baseline[0]);
    result.delta_y_mg = fabsf(stimulated[1] - baseline[1]);
    result.delta_z_mg = fabsf(stimulated[2] - baseline[2]);

    result.passed = (result.delta_x_mg >= ST_MIN_MG && result.delta_x_mg <= ST_MAX_MG) &&
                    (result.delta_y_mg >= ST_MIN_MG && result.delta_y_mg <= ST_MAX_MG) &&
                    (result.delta_z_mg >= ST_MIN_MG && result.delta_z_mg <= ST_MAX_MG);

    // Disable self-test, power down
    iis3dwb_xl_self_test_set(&dev_ctx, IIS3DWB_XL_ST_DISABLE);
    iis3dwb_xl_data_rate_set(&dev_ctx, IIS3DWB_XL_ODR_OFF);
    iis3dwb_xl_full_scale_set(&dev_ctx, g_full_scale);

    snprintf(result.detail, sizeof(result.detail),
             "Self-test: %s\n"
             "  X: %.1f mg [%s]\n"
             "  Y: %.1f mg [%s]\n"
             "  Z: %.1f mg [%s]",
             result.passed ? "PASS" : "FAIL",
             result.delta_x_mg, (result.delta_x_mg >= ST_MIN_MG && result.delta_x_mg <= ST_MAX_MG) ? "OK" : "FAIL",
             result.delta_y_mg, (result.delta_y_mg >= ST_MIN_MG && result.delta_y_mg <= ST_MAX_MG) ? "OK" : "FAIL",
             result.delta_z_mg, (result.delta_z_mg >= ST_MIN_MG && result.delta_z_mg <= ST_MAX_MG) ? "OK" : "FAIL");

    ESP_LOGI(TAG, "%s", result.detail);
    return result;
}

acq_calibration_result_t acquisition_perform_calibration(void) {
    acq_calibration_result_t result = {.success = false};
    int16_t raw[3];
    float mean[3] = {0};

    // Step 1: Disable offsets while measuring, configure sensor
    iis3dwb_usr_offset_block_set(&dev_ctx, 0);
    iis3dwb_xl_full_scale_set(&dev_ctx, IIS3DWB_4g);
    iis3dwb_block_data_update_set(&dev_ctx, 1);
    iis3dwb_xl_data_rate_set(&dev_ctx, IIS3DWB_XL_ODR_26k7Hz);

    vTaskDelay(pdMS_TO_TICKS(200));

    // Discard
    for (int i = 0; i < CAL_SAMPLES_DISCARD; i++) {
        uint8_t drdy = 0;
        do { iis3dwb_xl_flag_data_ready_get(&dev_ctx, &drdy); } while (!drdy);
        iis3dwb_acceleration_raw_get(&dev_ctx, raw);
    }
    // Average
    for (int i = 0; i < CAL_SAMPLES_AVERAGE; i++) {
        uint8_t drdy = 0;
        do { iis3dwb_xl_flag_data_ready_get(&dev_ctx, &drdy); } while (!drdy);
        iis3dwb_acceleration_raw_get(&dev_ctx, raw);
        mean[0] += iis3dwb_from_fs4g_to_mg(raw[0]);
        mean[1] += iis3dwb_from_fs4g_to_mg(raw[1]);
        mean[2] += iis3dwb_from_fs4g_to_mg(raw[2]);
    }
    for (int i = 0; i < 3; i++) mean[i] /= CAL_SAMPLES_AVERAGE;

    // Compute offset
    result.offset_x_mg = -mean[0];
    result.offset_y_mg = -mean[1];
    result.offset_z_mg = -(mean[2] - 1000.0f); // Gravity correction

    // Apply
    apply_offset_registers(&dev_ctx, result.offset_x_mg, result.offset_y_mg, result.offset_z_mg);

    // Save to NVS & cache globals
    nvs_save_calibration(result.offset_x_mg, result.offset_y_mg, result.offset_z_mg);
    g_calibration_active = true;
    g_cal_offset_x_mg = result.offset_x_mg;
    g_cal_offset_y_mg = result.offset_y_mg;
    g_cal_offset_z_mg = result.offset_z_mg;

    // Power down sensor & restore user scale
    iis3dwb_xl_data_rate_set(&dev_ctx, IIS3DWB_XL_ODR_OFF);
    iis3dwb_xl_full_scale_set(&dev_ctx, g_full_scale);

    snprintf(result.detail, sizeof(result.detail),
             "Calibration: SUCCESS\n"
             "  Measured at-rest: X=%.1f Y=%.1f Z=%.1f mg\n"
             "  Offsets applied:  X=%.1f Y=%.1f Z=%.1f mg",
             mean[0], mean[1], mean[2], result.offset_x_mg, result.offset_y_mg, result.offset_z_mg);

    ESP_LOGI(TAG, "%s", result.detail);
    result.success = true;
    return result;
}

// ----------------------------------------------------
// FreeRTOS SENSOR ACQUISITION & TRANSMISSION TASKS
// ----------------------------------------------------
void sensor_task(void *pvParameters) {
    stmdev_ctx_t *ctx = (stmdev_ctx_t *)pvParameters;
    static int16_t accum_buf[1024];
    static uint16_t accum_count = 0;
    static uint32_t packet_seq = 0;
    static fifo_packet_t pkt_buf[2];
    int pkt_idx = 0;

    while (1) {
        if (!streaming_enabled || !wifi_manager_is_connected()) {
            accum_count = 0;
            // Wait for immediate wakeup notification when streaming starts, or timeout
            ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(200));
            continue;
        }

        // Check for FIFO overrun and level
        iis3dwb_fifo_status_t fifo_status;
        if (iis3dwb_fifo_status_get(ctx, &fifo_status) != 0) {
            vTaskDelay(pdMS_TO_TICKS(5));
            continue;
        }
        uint16_t level = fifo_status.fifo_level;

        if (fifo_status.fifo_ovr) {
            g_fifo_overrun_count++;
            ESP_LOGE(TAG, "FIFO OVERRUN #%lu — resetting FIFO", (unsigned long)g_fifo_overrun_count);
            iis3dwb_fifo_mode_set(ctx, IIS3DWB_BYPASS_MODE);
            vTaskDelay(pdMS_TO_TICKS(1));
            iis3dwb_fifo_mode_set(ctx, IIS3DWB_STREAM_MODE);
            accum_count = 0;
            continue;
        }

        // Only read when we have a reasonable amount of data (>= 128 samples) to avoid high SPI polling overhead
        if (level >= 128) {
            uint16_t to_read = (level > FIFO_BATCH_SIZE) ? FIFO_BATCH_SIZE : level;
            if (iis3dwb_fifo_out_multi_raw_get(ctx, g_raw_fifo, to_read) == 0) {
                uint64_t t2 = esp_timer_get_time();
                acq_axis_t current_axis = g_selected_axis;

                for (uint16_t i = 0; i < to_read; i++) {
                    int16_t sample = 0;
                    if (current_axis == ACQ_AXIS_X) {
                        sample = (int16_t)(g_raw_fifo[i].data[1] << 8 | g_raw_fifo[i].data[0]);
                    } else if (current_axis == ACQ_AXIS_Y) {
                        sample = (int16_t)(g_raw_fifo[i].data[3] << 8 | g_raw_fifo[i].data[2]);
                    } else {
                        sample = (int16_t)(g_raw_fifo[i].data[5] << 8 | g_raw_fifo[i].data[4]);
                    }

                    accum_buf[accum_count++] = sample;

                    if (accum_count >= 1024) {
                        fifo_packet_t *pkt = &pkt_buf[pkt_idx];
                        pkt->seq = packet_seq++;
                        memcpy(pkt->data, accum_buf, sizeof(pkt->data));
                        pkt->full_scale_g = (uint16_t)fs_to_int(g_full_scale);
                        pkt->timestamp_us = t2;
                        pkt->axis = (current_axis == ACQ_AXIS_X) ? 'X' : ((current_axis == ACQ_AXIS_Y) ? 'Y' : 'Z');

                        if (xQueueSend(fifo_queue, pkt, 0) != pdPASS) {
                            // Queue full, packet dropped
                        }
                        pkt_idx ^= 1;
                        accum_count = 0;
                    }
                }

                g_last_activity_us = t2;
            }
            taskYIELD();
        } else {
            // Sleep for 5ms to wait for more data to accumulate
            vTaskDelay(pdMS_TO_TICKS(5));
        }
    }
}

void transmission_task(void *pvParameters) {
    fifo_packet_t pkt;
    while (1) {
        if (xQueueReceive(fifo_queue, &pkt, pdMS_TO_TICKS(100)) == pdPASS &&
            streaming_enabled && wifi_manager_is_connected() && udp_sock >= 0) {
            
            int ret = sendto(udp_sock, &pkt, sizeof(pkt), 0,
                             (struct sockaddr *)&g_udp_dest, sizeof(g_udp_dest));
            if (ret < 0) {
                ESP_LOGE(TAG, "sendto failed: errno=%d (%s)", errno, strerror(errno));
            }
        }
    }
}

// ----------------------------------------------------
// LOCAL CALIBRATION/SENSOR UTILITIES
// ----------------------------------------------------
static void iis3dwb_configure(stmdev_ctx_t *ctx) {
    iis3dwb_reset_set(ctx, 1);
    vTaskDelay(pdMS_TO_TICKS(10));
    iis3dwb_xl_full_scale_set(ctx, g_full_scale);
    iis3dwb_block_data_update_set(ctx, 1);
    iis3dwb_fifo_watermark_set(ctx, FIFO_BATCH_SIZE);
}

static void sensor_power_down(stmdev_ctx_t *ctx) {
    iis3dwb_xl_data_rate_set(ctx, IIS3DWB_XL_ODR_OFF);
    iis3dwb_fifo_mode_set(ctx, IIS3DWB_BYPASS_MODE);
    ESP_LOGI(TAG, "Sensor powered down (ODR_OFF)");
}

static void apply_offset_registers(stmdev_ctx_t *ctx, float x_mg, float y_mg, float z_mg) {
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
    iis3dwb_usr_offset_block_set(ctx, 1);

    ESP_LOGI(TAG, "Offset registers set: X=%d Y=%d Z=%d (weight=%.0f mg/LSB)", reg_x, reg_y, reg_z, lsb);
}

static void nvs_save_calibration(float x, float y, float z) {
    nvs_handle_t h;
    if (nvs_open(NVS_CAL_NAMESPACE, NVS_READWRITE, &h) != ESP_OK) {
        ESP_LOGW(TAG, "Could not open NVS namespace %s for writing", NVS_CAL_NAMESPACE);
        return;
    }
    nvs_set_i32(h, "off_x", (int32_t)roundf(x * 1000.0f));
    nvs_set_i32(h, "off_y", (int32_t)roundf(y * 1000.0f));
    nvs_set_i32(h, "off_z", (int32_t)roundf(z * 1000.0f));
    nvs_commit(h);
    nvs_close(h);
    ESP_LOGI(TAG, "Calibration offsets saved to NVS");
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

static void nvs_save_full_scale(uint8_t fs_g) {
    nvs_handle_t h;
    if (nvs_open(NVS_CAL_NAMESPACE, NVS_READWRITE, &h) != ESP_OK) {
        ESP_LOGW(TAG, "Could not open NVS for FS save");
        return;
    }
    nvs_set_u8(h, "fs_g", fs_g);
    nvs_commit(h);
    nvs_close(h);
}

static uint8_t nvs_load_full_scale(void) {
    nvs_handle_t h;
    if (nvs_open(NVS_CAL_NAMESPACE, NVS_READONLY, &h) != ESP_OK) {
        return 4;  // Default ±4g
    }
    uint8_t val = 4;
    nvs_get_u8(h, "fs_g", &val);
    nvs_close(h);
    // Validate
    if (val != 2 && val != 4 && val != 8 && val != 16) {
        val = 4;
    }
    return val;
}

static int fs_to_int(iis3dwb_fs_xl_t fs) {
    switch (fs) {
        case IIS3DWB_2g:  return 2;
        case IIS3DWB_4g:  return 4;
        case IIS3DWB_8g:  return 8;
        case IIS3DWB_16g: return 16;
        default:          return 0;
    }
}

uint16_t acquisition_get_active_port(void) {
    return ntohs(g_udp_dest.sin_port);
}

