#ifndef WIFI_MANAGER_H
#define WIFI_MANAGER_H

#include <stdbool.h>

#include <stddef.h>
#include "esp_err.h"

void wifi_manager_init(void);
bool wifi_manager_is_connected(void);
int wifi_manager_get_rssi(void);
void wifi_manager_set_power_save(bool enable);
esp_err_t wifi_manager_get_ip_str(char *ip_str, size_t max_len);

#endif // WIFI_MANAGER_H
