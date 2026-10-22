#ifndef MQTT_MANAGER_H
#define MQTT_MANAGER_H

#include <stdbool.h>

void mqtt_manager_init(void);
void mqtt_manager_publish_status(const char *state, int rssi);
void mqtt_manager_publish_ota_status(const char *state, int progress);
void mqtt_manager_update_broker(const char *new_ip);
void mqtt_manager_on_ip_acquired(void);

#endif // MQTT_MANAGER_H
