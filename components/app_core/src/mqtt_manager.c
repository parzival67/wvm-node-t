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

  char json_payload[256];
  snprintf(json_payload, sizeof(json_payload),
           "{\"state\":\"%s\",\"rssi\":%d,\"ip\":\"%s\",\"port\":%d,\"passkey\":\"%s\"}",
           state, rssi, ip_str, port, g_device_config.passkey);
  esp_mqtt_client_publish(mqtt_client, topic_status, json_payload, 0, 1, 0);
  ESP_LOGD(TAG, "Published status: %s", json_payload);
}

void mqtt_manager_publish_ota_status(const char *state, int progress) {
  if (!mqtt_connected || mqtt_client == NULL) {
    return;
  }
  char ip_str[32] = "0.0.0.0";
  wifi_manager_get_ip_str(ip_str, sizeof(ip_str));

  char json_payload[256];
  snprintf(json_payload, sizeof(json_payload),
           "{\"state\":\"%s\",\"rssi\":%d,\"ip\":\"%s\",\"progress\":%d,\"passkey\":\"%s\"}",
           state, wifi_manager_get_rssi(), ip_str, progress, g_device_config.passkey);
  esp_mqtt_client_publish(mqtt_client, topic_status, json_payload, 0, 1, 0);
  ESP_LOGD(TAG, "Published OTA status: %s", json_payload);
}

static void mqtt_status_task(void *pvParameters) {
  while (1) {
    if (mqtt_connected) {
      const char *state = device_manager_get_state_string();
      int rssi = wifi_manager_get_rssi();
      mqtt_manager_publish_status(state, rssi);
    }
    vTaskDelay(pdMS_TO_TICKS(10000));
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
  };

  mqtt_client = esp_mqtt_client_init(&mqtt_cfg);
  esp_mqtt_client_register_event(mqtt_client, ESP_EVENT_ANY_ID,
                                 mqtt_event_handler, NULL);
  esp_mqtt_client_start(mqtt_client);

  xTaskCreate(mqtt_status_task, "MQTTStatus", 4096, NULL, 2, NULL);
}
