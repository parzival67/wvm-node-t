#include "command_router.h"
#include "acquisition.h"
#include "cJSON.h"
#include "device_manager.h"
#include "esp_log.h"
#include "esp_system.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "mqtt_manager.h"
#include "nvs_config.h"
#include "ota_manager.h"
#include "wifi_manager.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>


static const char *TAG = "CMD_ROUTER";

void command_router_dispatch(const char *payload, size_t len) {
  if (len == 0)
    return;

  // Null terminate payload safely
  char *cmd = malloc(len + 1);
  if (!cmd)
    return;
  memcpy(cmd, payload, len);
  cmd[len] = '\0';

  ESP_LOGI(TAG, "Raw payload received: '%s' (len: %d)", cmd, (int)len);

  // Trim leading whitespace
  char *start = cmd;
  while (*start && *start <= ' ') {
    start++;
  }

  // Trim trailing whitespace
  char *end = start + strlen(start) - 1;
  while (end >= start && (*end == '\n' || *end == '\r' || *end <= ' ')) {
    *end = '\0';
    end--;
  }

  if (*start == '\0') {
    free(cmd);
    return;
  }

  // Passkey verification
  size_t passkey_len = strlen(g_device_config.passkey);
  if (strncmp(start, g_device_config.passkey, passkey_len) != 0 ||
      start[passkey_len] != ' ') {
    ESP_LOGW(
        TAG,
        "Security violation: command rejected due to invalid/missing passkey");
    free(cmd);
    return;
  }
  start += passkey_len + 1; // Advance past passkey and space
  while (*start && *start <= ' ') {
    start++;
  }

  ESP_LOGI(TAG, "Received command: '%s'", start);

  // ---- START ----
  if (strncmp(start, "START", 5) == 0) {
    int target_port = g_device_config.udp_port;
    char target_ip[64];
    strncpy(target_ip, g_device_config.udp_target_ip, sizeof(target_ip) - 1);
    target_ip[sizeof(target_ip) - 1] = '\0';

    // Check if a target port or IP:PORT is specified
    if (strlen(start) > 5 && start[5] == ' ') {
      char arg[64];
      if (sscanf(start + 6, "%s", arg) == 1) {
        char *colon = strchr(arg, ':');
        if (colon) {
          *colon = '\0';
          strncpy(target_ip, arg, sizeof(target_ip) - 1);
          target_port = atoi(colon + 1);
        } else {
          target_port = atoi(arg);
        }
      }
    }

    device_manager_start_streaming(target_ip, target_port);
  }
  // ---- STOP ----
  else if (strcmp(start, "STOP") == 0) {
    device_manager_stop_streaming();
  }
  // ---- SET_FS ----
  else if (strncmp(start, "SET_FS ", 7) == 0) {
    int fs = atoi(start + 7);
    acquisition_set_full_scale(fs);
  }
  // ---- SET_AXIS ----
  else if (strncmp(start, "SET_AXIS ", 9) == 0) {
    char axis_char = start[9];
    if (axis_char == 'X' || axis_char == 'x') {
      acquisition_set_axis(ACQ_AXIS_X);
    } else if (axis_char == 'Y' || axis_char == 'y') {
      acquisition_set_axis(ACQ_AXIS_Y);
    } else if (axis_char == 'Z' || axis_char == 'z') {
      acquisition_set_axis(ACQ_AXIS_Z);
    } else {
      ESP_LOGE(TAG, "Invalid axis: %c. Use X, Y, or Z.", axis_char);
    }
  }
  // ---- STATUS ----
  else if (strcmp(start, "STATUS") == 0) {
    // Trigger status publication immediately
    const char *state = device_manager_get_state_string();
    int rssi = wifi_manager_get_rssi();
    mqtt_manager_publish_status(state, rssi);
  }
  // ---- SELF_TEST ----
  else if (strcmp(start, "SELF_TEST") == 0) {
    if (device_manager_get_state() != DEVICE_STATE_IDLE) {
      ESP_LOGE(TAG, "Cannot run self-test: Device is not IDLE");
    } else {
      acq_self_test_result_t st = acquisition_perform_self_test();
      const char *state = device_manager_get_state_string();
      int rssi = wifi_manager_get_rssi();
      mqtt_manager_publish_status(state, rssi);
      ESP_LOGI(TAG, "Self-test complete (%s), published fresh status immediately", st.passed ? "PASS" : "FAIL");
    }
  }
  // ---- CALIBRATE ----
  else if (strcmp(start, "CALIBRATE") == 0) {
    if (device_manager_get_state() != DEVICE_STATE_IDLE) {
      ESP_LOGE(TAG, "Cannot calibrate: Device is not IDLE");
    } else {
      // Auto run self-test first
      acq_self_test_result_t st = acquisition_perform_self_test();
      if (!st.passed) {
        ESP_LOGE(TAG, "Self-test failed, aborting calibration");
      } else {
        acquisition_perform_calibration();
      }
      const char *state = device_manager_get_state_string();
      int rssi = wifi_manager_get_rssi();
      mqtt_manager_publish_status(state, rssi);
      ESP_LOGI(TAG, "Calibration complete, published fresh status immediately");
    }
  }
  // ---- GET_CAL / GET_CALIBRATION ----
  else if (strcmp(start, "GET_CAL") == 0 || strcmp(start, "GET_CALIBRATION") == 0) {
    ESP_LOGI(TAG, "Calibration offsets requested, publishing status immediately");
    const char *state = device_manager_get_state_string();
    int rssi = wifi_manager_get_rssi();
    mqtt_manager_publish_status(state, rssi);
  }
  // ---- OTA ----
  else if (strncmp(start, "OTA ", 4) == 0) {
    if (device_manager_get_state() != DEVICE_STATE_IDLE) {
      ESP_LOGE(TAG, "Cannot run OTA: Device is not IDLE");
    } else {
      const char *url = start + 4;
      while (*url && *url <= ' ') {
        url++;
      }
      if (strlen(url) > 0) {
        ota_manager_start(url);
      } else {
        ESP_LOGE(TAG, "OTA URL required");
      }
    }
  }
  // ---- REBOOT ----
  else if (strcmp(start, "REBOOT") == 0) {
    ESP_LOGI(TAG, "Reboot command received. Restarting system...");
    esp_restart();
  } else {
    ESP_LOGE(TAG, "Unknown command: '%s'", start);
  }

  // Publish updated status immediately after processing any command
  const char *state = device_manager_get_state_string();
  int rssi = wifi_manager_get_rssi();
  mqtt_manager_publish_status(state, rssi);

  free(cmd);
}

void command_router_dispatch_config(const char *payload, size_t len) {
  if (len == 0)
    return;

  // Try parsing as JSON first
  cJSON *root = cJSON_ParseWithLength(payload, len);
  if (root == NULL) {
    // Not valid JSON, try parsing as KEY=VALUE string
    char *line = malloc(len + 1);
    if (!line)
      return;
    memcpy(line, payload, len);
    line[len] = '\0';

    // Passkey verification for KEY=VALUE
    size_t passkey_len = strlen(g_device_config.passkey);
    if (strncmp(line, g_device_config.passkey, passkey_len) != 0 ||
        line[passkey_len] != ' ') {
      ESP_LOGW(TAG, "Security violation: config KEY=VALUE rejected due to "
                    "invalid/missing passkey");
      free(line);
      return;
    }
    char *cfg_start = line + passkey_len + 1;

    char *eq = strchr(cfg_start, '=');
    if (eq) {
      *eq = '\0';
      char *key = cfg_start;
      char *val = eq + 1;
      // Trim whitespace
      while (*key && *key <= ' ')
        key++;
      char *kend = key + strlen(key) - 1;
      while (kend >= key && *kend <= ' ') {
        *kend = '\0';
        kend--;
      }

      while (*val && *val <= ' ')
        val++;
      char *vend = val + strlen(val) - 1;
      while (vend >= val && *vend <= ' ') {
        *vend = '\0';
        vend--;
      }

      device_config_t new_cfg = g_device_config;
      bool updated = false;

      if (strcmp(key, "ssid") == 0) {
        strncpy(new_cfg.wifi_ssid, val, sizeof(new_cfg.wifi_ssid) - 1);
        updated = true;
      } else if (strcmp(key, "pass") == 0) {
        strncpy(new_cfg.wifi_pass, val, sizeof(new_cfg.wifi_pass) - 1);
        updated = true;
      } else if (strcmp(key, "broker") == 0) {
        strncpy(new_cfg.mqtt_broker_url, val,
                sizeof(new_cfg.mqtt_broker_url) - 1);
        updated = true;
      } else if (strcmp(key, "udp_ip") == 0) {
        strncpy(new_cfg.udp_target_ip, val, sizeof(new_cfg.udp_target_ip) - 1);
        updated = true;
      } else if (strcmp(key, "udp_port") == 0) {
        new_cfg.udp_port = atoi(val);
        updated = true;
      } else if (strcmp(key, "meas_int") == 0) {
        new_cfg.measurement_interval_sec = atoi(val);
        updated = true;
      } else if (strcmp(key, "str_dur") == 0) {
        new_cfg.stream_duration_sec = atoi(val);
        updated = true;
      } else if (strcmp(key, "mqusr") == 0) {
        strncpy(new_cfg.mqtt_user, val, sizeof(new_cfg.mqtt_user) - 1);
        updated = true;
      } else if (strcmp(key, "mqpwd") == 0) {
        strncpy(new_cfg.mqtt_pass, val, sizeof(new_cfg.mqtt_pass) - 1);
        updated = true;
      } else if (strcmp(key, "idle_to") == 0) {
        new_cfg.idle_timeout_sec = atoi(val);
        updated = true;
      } else if (strcmp(key, "passkey") == 0) {
        strncpy(new_cfg.passkey, val, sizeof(new_cfg.passkey) - 1);
        updated = true;
      }

      if (updated) {
        nvs_config_save(&new_cfg);
        ESP_LOGI(TAG,
                 "Config variable '%s' updated to '%s'. Rebooting system in 1 "
                 "second...",
                 key, val);
        vTaskDelay(pdMS_TO_TICKS(1000));
        esp_restart();
      }
    }
    free(line);
    return;
  }

  // Process JSON configs - check passkey first
  cJSON *pk = cJSON_GetObjectItem(root, "passkey");
  if (!cJSON_IsString(pk) ||
      strcmp(pk->valuestring, g_device_config.passkey) != 0) {
    ESP_LOGW(TAG, "Security violation: config update rejected due to "
                  "invalid/missing passkey JSON field");
    cJSON_Delete(root);
    return;
  }

  device_config_t new_cfg = g_device_config;
  bool updated = false;

  cJSON *item = cJSON_GetObjectItem(root, "ssid");
  if (cJSON_IsString(item)) {
    strncpy(new_cfg.wifi_ssid, item->valuestring,
            sizeof(new_cfg.wifi_ssid) - 1);
    updated = true;
  }

  item = cJSON_GetObjectItem(root, "pass");
  if (cJSON_IsString(item)) {
    strncpy(new_cfg.wifi_pass, item->valuestring,
            sizeof(new_cfg.wifi_pass) - 1);
    updated = true;
  }

  item = cJSON_GetObjectItem(root, "broker");
  if (cJSON_IsString(item)) {
    strncpy(new_cfg.mqtt_broker_url, item->valuestring,
            sizeof(new_cfg.mqtt_broker_url) - 1);
    updated = true;
  }

  item = cJSON_GetObjectItem(root, "udp_ip");
  if (cJSON_IsString(item)) {
    strncpy(new_cfg.udp_target_ip, item->valuestring,
            sizeof(new_cfg.udp_target_ip) - 1);
    updated = true;
  }

  item = cJSON_GetObjectItem(root, "udp_port");
  if (cJSON_IsNumber(item)) {
    new_cfg.udp_port = item->valueint;
    updated = true;
  }

  item = cJSON_GetObjectItem(root, "meas_int");
  if (cJSON_IsNumber(item)) {
    new_cfg.measurement_interval_sec = item->valueint;
    updated = true;
  }

  item = cJSON_GetObjectItem(root, "str_dur");
  if (cJSON_IsNumber(item)) {
    new_cfg.stream_duration_sec = item->valueint;
    updated = true;
  }

  item = cJSON_GetObjectItem(root, "mqusr");
  if (cJSON_IsString(item)) {
    strncpy(new_cfg.mqtt_user, item->valuestring,
            sizeof(new_cfg.mqtt_user) - 1);
    updated = true;
  }

  item = cJSON_GetObjectItem(root, "mqpwd");
  if (cJSON_IsString(item)) {
    strncpy(new_cfg.mqtt_pass, item->valuestring,
            sizeof(new_cfg.mqtt_pass) - 1);
    updated = true;
  }

  item = cJSON_GetObjectItem(root, "idle_to");
  if (cJSON_IsNumber(item)) {
    new_cfg.idle_timeout_sec = item->valueint;
    updated = true;
  }

  item = cJSON_GetObjectItem(root, "new_passkey");
  if (cJSON_IsString(item)) {
    strncpy(new_cfg.passkey, item->valuestring, sizeof(new_cfg.passkey) - 1);
    updated = true;
  }

  if (updated) {
    nvs_config_save(&new_cfg);
    ESP_LOGI(TAG, "Config updated via JSON. Rebooting system in 1 second to "
                  "apply changes...");
    vTaskDelay(pdMS_TO_TICKS(1000));
    esp_restart();
  }

  cJSON_Delete(root);
}

