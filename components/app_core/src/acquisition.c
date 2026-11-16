#include "acquisition.h"
#include "config_defaults.h"
#include "driver/gpio.h"
#include "driver/spi_master.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_heap_caps.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "iis3dwb_port.h"
#include "iis3dwb_reg.h"
#include "lwip/sockets.h"
#include "nvs.h"
#include "nvs_config.h"
#include "wifi_manager.h"
#include <math.h>
#include <string.h>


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

// Live streaming telemetry counters
static volatile uint32_t g_debug_pkts_sent = 0;
static volatile uint32_t g_debug_samples_read = 0;
static volatile int g_debug_sendto_err = 0;
static volatile uint16_t g_debug_last_level = 0;
static volatile int32_t g_debug_status_ret = 0;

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
#define CAL_SAMPLES_AVERAGE 1000
#define FIFO_BATCH_SIZE 256

typedef struct __attribute__((packed)) {
  int16_t x;
  int16_t y;
  int16_t z;
} acq_sample_3ch_t;

#define SAMPLES_PER_PACKET 200

typedef struct __attribute__((packed)) {
  uint32_t seq;
  acq_sample_3ch_t data[SAMPLES_PER_PACKET];
  uint16_t full_scale_g; // Active FS range sent to GUI (2, 4, 8, or 16)
  uint64_t timestamp_us;
  uint8_t axis; // 'A' = All 3 axes
} fifo_packet_t;

static iis3dwb_fifo_out_raw_t g_raw_fifo[FIFO_BATCH_SIZE];

// Forward declarations of local utilities
static void iis3dwb_configure(stmdev_ctx_t *ctx);
static void sensor_power_down(stmdev_ctx_t *ctx);
static void apply_offset_registers(stmdev_ctx_t *ctx, float x_mg, float y_mg,
                                   float z_mg);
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
    while (1)
      vTaskDelay(1000);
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

  // Allocate FreeRTOS queue in PSRAM to conserve internal SRAM
  static uint8_t *s_queue_storage = NULL;
  static StaticQueue_t *s_queue_struct = NULL;

  if (s_queue_storage == NULL) {
    s_queue_storage = (uint8_t *)heap_caps_malloc(256 * sizeof(fifo_packet_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  }
  if (s_queue_struct == NULL) {
    s_queue_struct = (StaticQueue_t *)heap_caps_malloc(sizeof(StaticQueue_t), MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
  }

  if (s_queue_storage && s_queue_struct) {
    fifo_queue = xQueueCreateStatic(256, sizeof(fifo_packet_t), s_queue_storage, s_queue_struct);
    ESP_LOGI(TAG, "fifo_queue created statically in PSRAM (256 packets, %u KB)", (unsigned)(256 * sizeof(fifo_packet_t) / 1024));
  } else {
    ESP_LOGW(TAG, "PSRAM static queue alloc failed (storage=%p, struct=%p), falling back to internal RAM",
             s_queue_storage, s_queue_struct);
    fifo_queue = xQueueCreate(32, sizeof(fifo_packet_t));
  }

  if (fifo_queue == NULL) {
    ESP_LOGE(TAG, "CRITICAL: Failed to allocate fifo_queue!");
  }

  // Start background FreeRTOS tasks
  extern void sensor_task(void *pvParameters);
  extern void transmission_task(void *pvParameters);
  xTaskCreatePinnedToCore(sensor_task, "Sensor", 8192, &dev_ctx, 6,
                          &sensor_task_handle, 1);
  xTaskCreatePinnedToCore(transmission_task, "UDP_Tx", 12288, NULL, 5, NULL, 0);
}

void acquisition_start_streaming(const char *target_ip, uint16_t target_port) {
  // Sanitize target IP & port with NVS fallbacks
  const char *ip_to_use = (target_ip && strlen(target_ip) > 0) ? target_ip : g_device_config.udp_target_ip;
  uint16_t port_to_use = (target_port > 0) ? target_port : g_device_config.udp_port;

  if (streaming_enabled) {
    g_udp_dest.sin_family = AF_INET;
    g_udp_dest.sin_port = htons(port_to_use);
    g_udp_dest.sin_addr.s_addr = inet_addr(ip_to_use);
    g_last_activity_us = esp_timer_get_time();
    ESP_LOGI(TAG, "Streaming already active; updated destination to %s:%d", ip_to_use, port_to_use);
    return;
  }

  memset(&g_udp_dest, 0, sizeof(g_udp_dest));
  g_udp_dest.sin_family = AF_INET;
  g_udp_dest.sin_port = htons(port_to_use);
  g_udp_dest.sin_addr.s_addr = inet_addr(ip_to_use);

  // Open socket if closed
  if (udp_sock < 0) {
    udp_sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
    if (udp_sock < 0) {
      ESP_LOGE(TAG, "Failed to create UDP socket!");
    } else {
      int sndbuf = 65536;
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

  ESP_LOGI(TAG, "Acquisition started, streaming raw UDP to %s:%d", target_ip,
           target_port);
}

void acquisition_stop_streaming(void) {
  if (!streaming_enabled) {
    return;
  }
  streaming_enabled = false;
  sensor_power_down(&dev_ctx);
  if (fifo_queue != NULL) {
    xQueueReset(fifo_queue);
  }
  ESP_LOGI(TAG, "Acquisition stopped.");
}

bool acquisition_is_streaming(void) { return streaming_enabled; }

void acquisition_set_full_scale(uint8_t fs_g) {
  switch (fs_g) {
  case 2:
    g_full_scale = IIS3DWB_2g;
    break;
  case 4:
    g_full_scale = IIS3DWB_4g;
    break;
  case 8:
    g_full_scale = IIS3DWB_8g;
    break;
  case 16:
    g_full_scale = IIS3DWB_16g;
    break;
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

uint8_t acquisition_get_full_scale(void) { return fs_to_int(g_full_scale); }

void acquisition_set_axis(acq_axis_t axis) {
  g_selected_axis = axis;
  ESP_LOGI(TAG, "Acquisition set to 3-axis mode ('A')");
}

char acquisition_get_axis_char(void) {
  return 'A';
}

uint32_t acquisition_get_overrun_count(void) { return g_fifo_overrun_count; }

uint64_t acquisition_get_last_activity_us(void) { return g_last_activity_us; }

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
    do {
      iis3dwb_xl_flag_data_ready_get(&dev_ctx, &drdy);
    } while (!drdy);
    iis3dwb_acceleration_raw_get(&dev_ctx, raw);
  }
  for (int i = 0; i < ST_SAMPLES_AVERAGE; i++) {
    uint8_t drdy = 0;
    do {
      iis3dwb_xl_flag_data_ready_get(&dev_ctx, &drdy);
    } while (!drdy);
    iis3dwb_acceleration_raw_get(&dev_ctx, raw);
    baseline[0] += iis3dwb_from_fs4g_to_mg(raw[0]);
    baseline[1] += iis3dwb_from_fs4g_to_mg(raw[1]);
    baseline[2] += iis3dwb_from_fs4g_to_mg(raw[2]);
  }
  for (int i = 0; i < 3; i++)
    baseline[i] /= ST_SAMPLES_AVERAGE;

  // Enable positive self-test
  iis3dwb_xl_self_test_set(&dev_ctx, IIS3DWB_XL_ST_POSITIVE);
  vTaskDelay(pdMS_TO_TICKS(100));

  // Discard and average stimulated
  for (int i = 0; i < ST_SAMPLES_DISCARD; i++) {
    uint8_t drdy = 0;
    do {
      iis3dwb_xl_flag_data_ready_get(&dev_ctx, &drdy);
    } while (!drdy);
    iis3dwb_acceleration_raw_get(&dev_ctx, raw);
  }
  for (int i = 0; i < ST_SAMPLES_AVERAGE; i++) {
    uint8_t drdy = 0;
    do {
      iis3dwb_xl_flag_data_ready_get(&dev_ctx, &drdy);
    } while (!drdy);
    iis3dwb_acceleration_raw_get(&dev_ctx, raw);
    stimulated[0] += iis3dwb_from_fs4g_to_mg(raw[0]);
    stimulated[1] += iis3dwb_from_fs4g_to_mg(raw[1]);
    stimulated[2] += iis3dwb_from_fs4g_to_mg(raw[2]);
  }
  for (int i = 0; i < 3; i++)
    stimulated[i] /= ST_SAMPLES_AVERAGE;

  result.delta_x_mg = fabsf(stimulated[0] - baseline[0]);
  result.delta_y_mg = fabsf(stimulated[1] - baseline[1]);
  result.delta_z_mg = fabsf(stimulated[2] - baseline[2]);

  result.passed =
      (result.delta_x_mg >= ST_MIN_MG && result.delta_x_mg <= ST_MAX_MG) &&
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
           result.passed ? "PASS" : "FAIL", result.delta_x_mg,
           (result.delta_x_mg >= ST_MIN_MG && result.delta_x_mg <= ST_MAX_MG)
               ? "OK"
               : "FAIL",
           result.delta_y_mg,
           (result.delta_y_mg >= ST_MIN_MG && result.delta_y_mg <= ST_MAX_MG)
               ? "OK"
               : "FAIL",
           result.delta_z_mg,
           (result.delta_z_mg >= ST_MIN_MG && result.delta_z_mg <= ST_MAX_MG)
               ? "OK"
               : "FAIL");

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
    do {
      iis3dwb_xl_flag_data_ready_get(&dev_ctx, &drdy);
    } while (!drdy);
    iis3dwb_acceleration_raw_get(&dev_ctx, raw);
  }
  // Average
  for (int i = 0; i < CAL_SAMPLES_AVERAGE; i++) {
    uint8_t drdy = 0;
    do {
      iis3dwb_xl_flag_data_ready_get(&dev_ctx, &drdy);
    } while (!drdy);
    iis3dwb_acceleration_raw_get(&dev_ctx, raw);
    mean[0] += iis3dwb_from_fs4g_to_mg(raw[0]);
    mean[1] += iis3dwb_from_fs4g_to_mg(raw[1]);
    mean[2] += iis3dwb_from_fs4g_to_mg(raw[2]);
  }
  for (int i = 0; i < 3; i++)
    mean[i] /= CAL_SAMPLES_AVERAGE;

  // Compute offset
  result.offset_x_mg = mean[0];
  result.offset_y_mg = mean[1];
  result.offset_z_mg = mean[2] - 1000.0f; // Gravity correction

  // Apply
  apply_offset_registers(&dev_ctx, result.offset_x_mg, result.offset_y_mg,
                         result.offset_z_mg);

  // Save to NVS & cache globals
  nvs_save_calibration(result.offset_x_mg, result.offset_y_mg,
                       result.offset_z_mg);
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
           mean[0], mean[1], mean[2], result.offset_x_mg, result.offset_y_mg,
           result.offset_z_mg);

  ESP_LOGI(TAG, "%s", result.detail);
  result.success = true;
  return result;
}

// ----------------------------------------------------
// FreeRTOS SENSOR ACQUISITION & TRANSMISSION TASKS
// ----------------------------------------------------
void sensor_task(void *pvParameters) {
  stmdev_ctx_t *ctx = (stmdev_ctx_t *)pvParameters;
  static acq_sample_3ch_t accum_buf[SAMPLES_PER_PACKET];
  static uint16_t accum_count = 0;
  static uint32_t packet_seq = 0;
  static fifo_packet_t pkt_buf[2];
  int pkt_idx = 0;

  while (1) {
    if (!streaming_enabled || !wifi_manager_is_connected()) {
      accum_count = 0;
      ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(200));
      continue;
    }

    // Check for FIFO level and status
    iis3dwb_fifo_status_t fifo_status;
    int32_t s_ret = iis3dwb_fifo_status_get(ctx, &fifo_status);
    g_debug_status_ret = s_ret;
    if (s_ret != 0) {
      vTaskDelay(pdMS_TO_TICKS(1));
      continue;
    }
    uint16_t level = fifo_status.fifo_level;
    g_debug_last_level = level;

    if (fifo_status.fifo_ovr) {
      g_fifo_overrun_count++;
    }

    if (level >= 32) {
      uint16_t to_read = (level > FIFO_BATCH_SIZE) ? FIFO_BATCH_SIZE : level;
      if (iis3dwb_fifo_out_multi_raw_get(ctx, g_raw_fifo, to_read) == 0) {
        g_debug_samples_read += to_read;
        uint64_t t2 = esp_timer_get_time();

        for (uint16_t i = 0; i < to_read; i++) {
          accum_buf[accum_count].x =
              (int16_t)(g_raw_fifo[i].data[1] << 8 | g_raw_fifo[i].data[0]);
          accum_buf[accum_count].y =
              (int16_t)(g_raw_fifo[i].data[3] << 8 | g_raw_fifo[i].data[2]);
          accum_buf[accum_count].z =
              (int16_t)(g_raw_fifo[i].data[5] << 8 | g_raw_fifo[i].data[4]);
          accum_count++;

          if (accum_count >= SAMPLES_PER_PACKET) {
            fifo_packet_t *pkt = &pkt_buf[pkt_idx];
            pkt->seq = packet_seq++;
            memcpy(pkt->data, accum_buf, sizeof(pkt->data));
            pkt->full_scale_g = (uint16_t)fs_to_int(g_full_scale);
            pkt->timestamp_us = t2;
            pkt->axis = 'A'; // 'A' = All 3 axes

            if (fifo_queue && xQueueSend(fifo_queue, pkt, pdMS_TO_TICKS(20)) != pdPASS) {
              ESP_LOGW(TAG, "fifo_queue full, dropped pkt seq=%lu", (unsigned long)pkt->seq);
            }
            pkt_idx ^= 1;
            accum_count = 0;
          }
        }

        g_last_activity_us = t2;
      }
      vTaskDelay(pdMS_TO_TICKS(1));
    } else {
      vTaskDelay(pdMS_TO_TICKS(1));
    }
  }
}

void transmission_task(void *pvParameters) {
  fifo_packet_t pkt;
  while (1) {
    if (!streaming_enabled || !wifi_manager_is_connected() || udp_sock < 0 || fifo_queue == NULL) {
      vTaskDelay(pdMS_TO_TICKS(10));
      continue;
    }

    if (xQueueReceive(fifo_queue, &pkt, pdMS_TO_TICKS(50)) == pdPASS) {
      if (!streaming_enabled || udp_sock < 0) {
        continue;
      }

      int ret = -1;
      int retries = 0;
      while (streaming_enabled && wifi_manager_is_connected() && udp_sock >= 0) {
        ret = sendto(udp_sock, &pkt, sizeof(pkt), 0,
                     (struct sockaddr *)&g_udp_dest, sizeof(g_udp_dest));
        if (ret >= 0) {
          g_debug_pkts_sent++;
          break;
        }

        g_debug_sendto_err = errno;
        retries++;
        if (retries > 12) {
          ESP_LOGW(TAG, "sendto buffer congested (errno=%d), dropping pkt seq=%lu", errno, (unsigned long)pkt.seq);
          break;
        }
        // Yield 1 ms to allow Wi-Fi MAC layer and TCP/IP stack to flush TX ring buffers
        vTaskDelay(pdMS_TO_TICKS(1));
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

static void apply_offset_registers(stmdev_ctx_t *ctx, float x_mg, float y_mg,
                                   float z_mg) {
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

  ESP_LOGI(TAG, "Offset registers set: X=%d Y=%d Z=%d (weight=%.0f mg/LSB)",
           reg_x, reg_y, reg_z, lsb);
}

static void nvs_save_calibration(float x, float y, float z) {
  nvs_handle_t h;
  if (nvs_open(NVS_CAL_NAMESPACE, NVS_READWRITE, &h) != ESP_OK) {
    ESP_LOGW(TAG, "Could not open NVS namespace %s for writing",
             NVS_CAL_NAMESPACE);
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
    return 4; // Default ±4g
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
  case IIS3DWB_2g:
    return 2;
  case IIS3DWB_4g:
    return 4;
  case IIS3DWB_8g:
    return 8;
  case IIS3DWB_16g:
    return 16;
  default:
    return 0;
  }
}

uint16_t acquisition_get_active_port(void) {
  return ntohs(g_udp_dest.sin_port);
}

void acquisition_get_calibration_offsets(float *x_mg, float *y_mg, float *z_mg, bool *active) {
  if (x_mg) *x_mg = g_cal_offset_x_mg;
  if (y_mg) *y_mg = g_cal_offset_y_mg;
  if (z_mg) *z_mg = g_cal_offset_z_mg;
  if (active) *active = g_calibration_active;
}

void acquisition_get_debug_stats(uint32_t *tx_cnt, uint32_t *samples_cnt, uint16_t *q_len, uint16_t *last_level, int *last_errno, int32_t *status_ret) {
  if (tx_cnt) *tx_cnt = g_debug_pkts_sent;
  if (samples_cnt) *samples_cnt = g_debug_samples_read;
  if (q_len) *q_len = fifo_queue ? (uint16_t)uxQueueMessagesWaiting(fifo_queue) : 0;
  if (last_level) *last_level = g_debug_last_level;
  if (last_errno) *last_errno = g_debug_sendto_err;
  if (status_ret) *status_ret = g_debug_status_ret;
}

void acquisition_get_reg_dump(uint8_t *ctrl1, uint8_t *fctrl3, uint8_t *fctrl4, uint8_t *stat, uint16_t *fstat) {
  uint8_t c1=0, fc3=0, fc4=0, st=0, fs[2]={0};
  iis3dwb_read_reg(&dev_ctx, IIS3DWB_CTRL1_XL, &c1, 1);
  iis3dwb_read_reg(&dev_ctx, IIS3DWB_FIFO_CTRL3, &fc3, 1);
  iis3dwb_read_reg(&dev_ctx, IIS3DWB_FIFO_CTRL4, &fc4, 1);
  iis3dwb_read_reg(&dev_ctx, IIS3DWB_STATUS_REG, &st, 1);
  iis3dwb_read_reg(&dev_ctx, IIS3DWB_FIFO_STATUS1, fs, 2);
  if (ctrl1) *ctrl1 = c1;
  if (fctrl3) *fctrl3 = fc3;
  if (fctrl4) *fctrl4 = fc4;
  if (stat) *stat = st;
  if (fstat) *fstat = (uint16_t)fs[0] | ((uint16_t)fs[1] << 8);
}

