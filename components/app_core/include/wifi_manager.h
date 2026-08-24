#ifndef WIFI_MANAGER_H
#define WIFI_MANAGER_H

#include <stdbool.h>

#include <stddef.h>
#include "esp_err.h"

#include "esp_netif.h"

void wifi_manager_init(void);
bool wifi_manager_is_connected(void);
int wifi_manager_get_rssi(void);
void wifi_manager_set_power_save(bool enable);
esp_err_t wifi_manager_get_ip_str(char *ip_str, size_t max_len);
esp_netif_t *wifi_manager_get_netif(void);

#endif // WIFI_MANAGER_H
