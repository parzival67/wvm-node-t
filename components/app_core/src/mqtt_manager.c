#include "mqtt_manager.h"
#include "command_router.h"
#include "config_defaults.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "mqtt_client.h"
#include "nvs_config.h"
#include "wifi_manager.h"
#include "acquisition.h"
#include "ota_manager.h"
#include "esp_app_desc.h"

#include <stdio.h>
#include <string.h>


static const char *TAG = "MQTT_MGR";
static esp_mqtt_client_handle_t mqtt_client = NULL;
static bool mqtt_connected = false;

static char topic_command[128];
static char topic_config[128];
static char topic_status[128];

// Declared externally, defined in device_manager.c
extern const char *device_manager_get_state_string(void);

static void mqtt_event_handler(void *handler_args, esp_event_base_t base,
                               int32_t event_id, void *event_data) {
  esp_mqtt_event_handle_t event = event_data;
  switch ((esp_mqtt_event_id_t)event_id) {
  case MQTT_EVENT_CONNECTED:
    ESP_LOGI(TAG, "MQTT connected to broker");
    mqtt_connected = true;
    esp_mqtt_client_subscribe(mqtt_client, topic_command, 1);
    esp_mqtt_client_subscribe(mqtt_client, topic_config, 1);
    ESP_LOGI(TAG, "Subscribed to: %s and %s", topic_command, topic_config);
    mqtt_manager_publish_status(device_manager_get_state_string(),
                                wifi_manager_get_rssi());
    break;
  case MQTT_EVENT_DISCONNECTED:
    ESP_LOGI(TAG, "MQTT disconnected");
    mqtt_connected = false;
    break;
  case MQTT_EVENT_DATA:
    ESP_LOGI(TAG, "MQTT message received on topic %.*s", event->topic_len,
             event->topic);
    if (strncmp(event->topic, topic_command, event->topic_len) == 0) {
      command_router_dispatch(event->data, event->data_len);
    } else if (strncmp(event->topic, topic_config, event->topic_len) == 0) {
      command_router_dispatch_config(event->data, event->data_len);
    }
    break;
  case MQTT_EVENT_ERROR:
    ESP_LOGE(TAG, "MQTT_EVENT_ERROR");
    break;
  default:
    break;
  }
}

void mqtt_manager_publish_status(const char *state, int rssi) {
  if (!mqtt_connected || mqtt_client == NULL) {
    return;
  }
  char ip_str[32] = "0.0.0.0";
  wifi_manager_get_ip_str(ip_str, sizeof(ip_str));

  uint16_t port = 0;
  if (strcmp(state, "STREAMING") == 0) {
    port = acquisition_get_active_port();
  } else {
    port = g_device_config.udp_port;
  }

  float cal_x = 0.0f, cal_y = 0.0f, cal_z = 0.0f;
  bool cal_active = false;
  acquisition_get_calibration_offsets(&cal_x, &cal_y, &cal_z, &cal_active);

  uint32_t pkts = 0, samples = 0;
  uint16_t q_len = 0, last_lvl = 0;
  int last_err = 0;
  int32_t s_ret = 0;
  acquisition_get_debug_stats(&pkts, &samples, &q_len, &last_lvl, &last_err, &s_ret);

  uint8_t c1 = 0, fc3 = 0, fc4 = 0, st = 0;
  uint16_t fstat = 0;
  acquisition_get_reg_dump(&c1, &fc3, &fc4, &st, &fstat);

  const esp_app_desc_t *app_desc = esp_app_get_description();
  const char *fw_ver = (app_desc && app_desc->version[0]) ? app_desc->version : "v1.2.0";

  char json_payload[448];
  snprintf(json_payload, sizeof(json_payload),
           "{\"state\":\"%s\",\"rssi\":%d,\"ip\":\"%s\",\"port\":%d,\"firmware\":\"%s\",\"cal_x\":%.2f,\"cal_y\":%.2f,\"cal_z\":%.2f,\"cal_active\":%s,\"pkts\":%lu,\"samples\":%lu,\"q\":%u,\"lvl\":%u,\"err\":%d,\"s_ret\":%ld,\"c1\":%u,\"fc3\":%u,\"fc4\":%u,\"st\":%u,\"fstat\":%u,\"rst\":%d}",
           state, rssi, ip_str, port, fw_ver, cal_x, cal_y, cal_z, cal_active ? "true" : "false",
           (unsigned long)pkts, (unsigned long)samples, (unsigned)q_len, (unsigned)last_lvl, last_err, (long)s_ret,
           (unsigned)c1, (unsigned)fc3, (unsigned)fc4, (unsigned)st, (unsigned)fstat, (int)esp_reset_reason());
  esp_mqtt_client_publish(mqtt_client, topic_status, json_payload, 0, 1, 0);
  ESP_LOGD(TAG, "Published status: %s", json_payload);
}

void mqtt_manager_publish_ota_status(const char *state, int progress) {
  if (!mqtt_connected || mqtt_client == NULL) {
    return;
  }
  char ip_str[32] = "0.0.0.0";
  wifi_manager_get_ip_str(ip_str, sizeof(ip_str));

  char json_payload[192];
  snprintf(json_payload, sizeof(json_payload),
           "{\"state\":\"%s\",\"rssi\":%d,\"ip\":\"%s\",\"progress\":%d}",
           state, wifi_manager_get_rssi(), ip_str, progress);
  esp_mqtt_client_publish(mqtt_client, topic_status, json_payload, 0, 1, 0);
  ESP_LOGD(TAG, "Published OTA status: %s", json_payload);
}

static void mqtt_status_task(void *pvParameters) {
  while (1) {
    if (mqtt_connected && mqtt_client != NULL) {
      const char *state = device_manager_get_state_string();
      int rssi = wifi_manager_get_rssi();
      mqtt_manager_publish_status(state, rssi);
    }
    const char *st = device_manager_get_state_string();
    vTaskDelay(pdMS_TO_TICKS(strcmp(st, "STREAMING") == 0 ? 1000 : 15000));
  }
}

#include "lwip/sockets.h"

void mqtt_manager_update_broker(const char *new_ip) {
  if (new_ip == NULL || strlen(new_ip) >= 46) {
    ESP_LOGE(TAG, "Invalid broker IP/host length");
    return;
  }

  char current_ip[64] = {0};
  const char *start = strstr(g_device_config.mqtt_broker_url, "://");
  if (start) {
    start += 3;
    const char *end = strchr(start, ':');
    if (end) {
      size_t len = end - start;
      if (len < sizeof(current_ip)) {
        strncpy(current_ip, start, len);
      }
    } else {
      strncpy(current_ip, start, sizeof(current_ip) - 1);
    }
  }

  if (strcmp(current_ip, new_ip) == 0) {
    if (!mqtt_connected) {
      if (mqtt_client != NULL) {
        ESP_LOGI(TAG, "Broker IP unchanged (%s) but MQTT disconnected. Reconnecting...", new_ip);
        esp_mqtt_client_reconnect(mqtt_client);
        return;
      }
    } else {
      return;
    }
  }

  ESP_LOGI(TAG, "New broker discovered: %s (Current: %s). Updating configuration...", new_ip, current_ip);

  snprintf(g_device_config.mqtt_broker_url, sizeof(g_device_config.mqtt_broker_url), "mqtt://%.45s:1883", new_ip);
  strncpy(g_device_config.udp_target_ip, new_ip, sizeof(g_device_config.udp_target_ip) - 1);
  nvs_config_save(&g_device_config);

  if (mqtt_client != NULL) {
    ESP_LOGI(TAG, "Stopping MQTT client...");
    esp_mqtt_client_stop(mqtt_client);
    esp_mqtt_client_destroy(mqtt_client);
    mqtt_client = NULL;
    mqtt_connected = false;
  }

  ESP_LOGI(TAG, "Restarting MQTT client with new broker URI: %s", g_device_config.mqtt_broker_url);
  esp_mqtt_client_config_t mqtt_cfg = {
      .broker.address.uri = g_device_config.mqtt_broker_url,
      .credentials.username = g_device_config.mqtt_user,
      .credentials.authentication.password = g_device_config.mqtt_pass,
      .session.keepalive = 60,
      .session.disable_clean_session = false,
      .network.reconnect_timeout_ms = 2000,
      .network.timeout_ms = 10000,
  };
  mqtt_client = esp_mqtt_client_init(&mqtt_cfg);
  esp_mqtt_client_register_event(mqtt_client, ESP_EVENT_ANY_ID,
                                 mqtt_event_handler, NULL);
  esp_mqtt_client_start(mqtt_client);
}

void mqtt_manager_on_ip_acquired(void) {
  if (mqtt_client != NULL && !mqtt_connected) {
    ESP_LOGI(TAG, "IP acquired. Triggering MQTT reconnect to %s...", g_device_config.mqtt_broker_url);
    esp_mqtt_client_reconnect(mqtt_client);
  }
}

#include "esp_netif.h"

static bool is_ip_in_same_subnet(const char *broker_ip_str) {
    esp_netif_ip_info_t ip_info;
    esp_netif_t *netif = wifi_manager_get_netif();
    if (!netif) {
        return false;
    }
    if (esp_netif_get_ip_info(netif, &ip_info) != ESP_OK) {
        return false;
    }
    
    uint32_t broker_ip_addr = inet_addr(broker_ip_str);
    if (broker_ip_addr == INADDR_NONE) {
        return false;
    }
    
    uint32_t esp_subnet = ip_info.ip.addr & ip_info.netmask.addr;
    uint32_t broker_subnet = broker_ip_addr & ip_info.netmask.addr;
    
    return esp_subnet == broker_subnet;
}

static void mqtt_discovery_task(void *pvParameters) {
  struct sockaddr_in addr;
  int sock = -1;
  char rx_buffer[128];

  while (1) {
    if (!wifi_manager_is_connected()) {
      if (sock >= 0) {
        close(sock);
        sock = -1;
      }
      vTaskDelay(pdMS_TO_TICKS(1000));
      continue;
    }

    if (sock < 0) {
      sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
      if (sock < 0) {
        ESP_LOGE("MQTT_DISC", "Failed to create discovery socket");
        vTaskDelay(pdMS_TO_TICKS(2000));
        continue;
      }

      int reuse = 1;
      setsockopt(sock, SOL_SOCKET, SO_REUSEADDR, &reuse, sizeof(reuse));

      memset(&addr, 0, sizeof(addr));
      addr.sin_family = AF_INET;
      addr.sin_port = htons(12344);
      addr.sin_addr.s_addr = htonl(INADDR_ANY);

      if (bind(sock, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        ESP_LOGE("MQTT_DISC", "Failed to bind discovery socket");
        close(sock);
        sock = -1;
        vTaskDelay(pdMS_TO_TICKS(2000));
        continue;
      }
      ESP_LOGI("MQTT_DISC", "Listening for WVM broker UDP broadcasts on port 12344...");
    }

    struct sockaddr_in source_addr;
    socklen_t socklen = sizeof(source_addr);
    int len = recvfrom(sock, rx_buffer, sizeof(rx_buffer) - 1, 0,
                       (struct sockaddr *)&source_addr, &socklen);

    if (len < 0) {
      ESP_LOGE("MQTT_DISC", "recvfrom failed on discovery socket");
      close(sock);
      sock = -1;
      vTaskDelay(pdMS_TO_TICKS(2000));
      continue;
    }

    rx_buffer[len] = '\0';
    if (strncmp(rx_buffer, "WVM_BROKER:", 11) == 0) {
      char *new_ip = rx_buffer + 11;
      char *end = new_ip;
      while (*end && *end != '\r' && *end != '\n' && *end != ' ') {
        end++;
      }
      *end = '\0';

      if (strlen(new_ip) > 0) {
        if (is_ip_in_same_subnet(new_ip)) {
          mqtt_manager_update_broker(new_ip);
        } else {
          ESP_LOGD("MQTT_DISC", "Ignoring broker IP from different subnet: %s", new_ip);
        }
      }
    }
  }
}

void mqtt_manager_init(void) {
  snprintf(topic_command, sizeof(topic_command), MQTT_TOPIC_COMMAND_TEMPLATE,
           g_device_config.machine_id);
  snprintf(topic_config, sizeof(topic_config), MQTT_TOPIC_CONFIG_TEMPLATE,
           g_device_config.machine_id);
  snprintf(topic_status, sizeof(topic_status), MQTT_TOPIC_STATUS_TEMPLATE,
           g_device_config.machine_id);

  ESP_LOGI(TAG, "Initializing MQTT client for broker: %s",
           g_device_config.mqtt_broker_url);

  esp_mqtt_client_config_t mqtt_cfg = {
      .broker.address.uri = g_device_config.mqtt_broker_url,
      .credentials.username = g_device_config.mqtt_user,
      .credentials.authentication.password = g_device_config.mqtt_pass,
      .session.keepalive = 60,
      .session.disable_clean_session = false,
      .network.reconnect_timeout_ms = 2000,
      .network.timeout_ms = 10000,
  };

  mqtt_client = esp_mqtt_client_init(&mqtt_cfg);
  esp_mqtt_client_register_event(mqtt_client, ESP_EVENT_ANY_ID,
                                 mqtt_event_handler, NULL);
  esp_mqtt_client_start(mqtt_client);

  xTaskCreate(mqtt_status_task, "MQTTStatus", 4096, NULL, 2, NULL);
  xTaskCreate(mqtt_discovery_task, "MQTTDiscovery", 4096, NULL, 3, NULL);
}

