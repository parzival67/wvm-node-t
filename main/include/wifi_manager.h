#ifndef WIFI_MANAGER_H
#define WIFI_MANAGER_H

#include <stdbool.h>

void wifi_manager_init(void);
bool wifi_manager_is_connected(void);
int wifi_manager_get_rssi(void);
void wifi_manager_set_power_save(bool enable);

#endif // WIFI_MANAGER_H
