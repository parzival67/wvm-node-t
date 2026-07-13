#include "nvs_config.h"
#include "config_defaults.h"
#include "esp_mac.h"
#include "nvs.h"
#include <stdio.h>
#include <string.h>

#define NVS_NAMESPACE "sys_cfg"

device_config_t g_device_config;

void nvs_config_load_defaults(void) {
  memset(&g_device_config, 0, sizeof(device_config_t));
  strncpy(g_device_config.wifi_ssid, DEFAULT_WIFI_SSID, CONFIG_STR_MAX_LEN - 1);
  strncpy(g_device_config.wifi_pass, DEFAULT_WIFI_PASSWORD,
          CONFIG_STR_MAX_LEN - 1);
  g_device_config.use_static_ip = DEFAULT_WIFI_USE_STATIC;
  strncpy(g_device_config.static_ip, DEFAULT_STATIC_IP, CONFIG_STR_MAX_LEN - 1);
  strncpy(g_device_config.gateway_ip, DEFAULT_GATEWAY_IP,
          CONFIG_STR_MAX_LEN - 1);
  strncpy(g_device_config.netmask, DEFAULT_NETMASK, CONFIG_STR_MAX_LEN - 1);
  strncpy(g_device_config.udp_target_ip, DEFAULT_UDP_TARGET_IP,
          CONFIG_STR_MAX_LEN - 1);
  g_device_config.udp_port = DEFAULT_UDP_PORT;
  strncpy(g_device_config.mqtt_broker_url, DEFAULT_MQTT_BROKER_URL,
          CONFIG_STR_MAX_LEN - 1);
  strncpy(g_device_config.mqtt_user, DEFAULT_MQTT_USER, CONFIG_STR_MAX_LEN - 1);
  strncpy(g_device_config.mqtt_pass, DEFAULT_MQTT_PASS, CONFIG_STR_MAX_LEN - 1);
  g_device_config.idle_timeout_sec = DEFAULT_IDLE_TIMEOUT_SEC;
  g_device_config.measurement_interval_sec = DEFAULT_MEASUREMENT_INTERVAL_SEC;
  g_device_config.stream_duration_sec = DEFAULT_STREAM_DURATION_SEC;
  strncpy(g_device_config.passkey, DEFAULT_PASSKEY, CONFIG_STR_MAX_LEN - 1);

  // Generate machine ID from MAC address
  uint8_t mac[6];
  esp_read_mac(mac, ESP_MAC_WIFI_STA);
  snprintf(g_device_config.machine_id, CONFIG_STR_MAX_LEN,
           "WVM_NODE_SMC_%02X%02X%02X%02X%02X%02X", mac[0], mac[1], mac[2],
           mac[3], mac[4], mac[5]);
}

void nvs_config_init(void) {
  // NVS should be initialized in app_main, nothing special here
}

void nvs_config_load(void) {
  nvs_config_load_defaults();

  nvs_handle_t h;
  if (nvs_open(NVS_NAMESPACE, NVS_READONLY, &h) != ESP_OK) {
    printf("[CONFIG] NVS namespace not found, using defaults\n");
    return;
  }

  size_t size;

  size = CONFIG_STR_MAX_LEN;
  nvs_get_str(h, "ssid", g_device_config.wifi_ssid, &size);

  size = CONFIG_STR_MAX_LEN;
  nvs_get_str(h, "pass", g_device_config.wifi_pass, &size);

  uint8_t val_u8 = 0;
  if (nvs_get_u8(h, "static_en", &val_u8) == ESP_OK) {
    g_device_config.use_static_ip = (val_u8 != 0);
  }

  size = CONFIG_STR_MAX_LEN;
  nvs_get_str(h, "ip", g_device_config.static_ip, &size);

  size = CONFIG_STR_MAX_LEN;
  nvs_get_str(h, "gw", g_device_config.gateway_ip, &size);

  size = CONFIG_STR_MAX_LEN;
  nvs_get_str(h, "mask", g_device_config.netmask, &size);

  size = CONFIG_STR_MAX_LEN;
  nvs_get_str(h, "udp_ip", g_device_config.udp_target_ip, &size);

  uint16_t val_u16 = 0;
  if (nvs_get_u16(h, "udpport", &val_u16) == ESP_OK) {
    g_device_config.udp_port = val_u16;
  }

  size = CONFIG_STR_MAX_LEN;
  nvs_get_str(h, "mqurl", g_device_config.mqtt_broker_url, &size);

  size = CONFIG_STR_MAX_LEN;
  nvs_get_str(h, "passkey", g_device_config.passkey, &size);

  size = CONFIG_STR_MAX_LEN;
  nvs_get_str(h, "mqusr", g_device_config.mqtt_user, &size);

  size = CONFIG_STR_MAX_LEN;
  nvs_get_str(h, "mqpwd", g_device_config.mqtt_pass, &size);

  uint32_t val_u32 = 0;
  if (nvs_get_u32(h, "idle_to", &val_u32) == ESP_OK) {
    g_device_config.idle_timeout_sec = val_u32;
  }

  if (nvs_get_u32(h, "meas_int", &val_u32) == ESP_OK) {
    g_device_config.measurement_interval_sec = val_u32;
  }

  if (nvs_get_u32(h, "str_dur", &val_u32) == ESP_OK) {
    g_device_config.stream_duration_sec = val_u32;
  }

  nvs_close(h);
  printf("[CONFIG] Loaded settings from NVS. Machine ID: %s\n",
         g_device_config.machine_id);
}

void nvs_config_save(const device_config_t *cfg) {
  nvs_handle_t h;
  if (nvs_open(NVS_NAMESPACE, NVS_READWRITE, &h) != ESP_OK) {
    printf("[CONFIG] Failed to open NVS for write\n");
    return;
  }

  nvs_set_str(h, "ssid", cfg->wifi_ssid);
  nvs_set_str(h, "pass", cfg->wifi_pass);
  nvs_set_u8(h, "static_en", cfg->use_static_ip ? 1 : 0);
  nvs_set_str(h, "ip", cfg->static_ip);
  nvs_set_str(h, "gw", cfg->gateway_ip);
  nvs_set_str(h, "mask", cfg->netmask);
  nvs_set_str(h, "udp_ip", cfg->udp_target_ip);
  nvs_set_u16(h, "udpport", cfg->udp_port);
  nvs_set_str(h, "mqurl", cfg->mqtt_broker_url);
  nvs_set_str(h, "passkey", cfg->passkey);
  nvs_set_str(h, "mqusr", cfg->mqtt_user);
  nvs_set_str(h, "mqpwd", cfg->mqtt_pass);
  nvs_set_u32(h, "idle_to", cfg->idle_timeout_sec);
  nvs_set_u32(h, "meas_int", cfg->measurement_interval_sec);
  nvs_set_u32(h, "str_dur", cfg->stream_duration_sec);

  nvs_commit(h);
  nvs_close(h);

  // Copy to global structure
  memcpy(&g_device_config, cfg, sizeof(device_config_t));
  printf("[CONFIG] Saved settings to NVS\n");
}
