#ifndef OTA_MANAGER_H
#define OTA_MANAGER_H

#include <stdbool.h>

void ota_manager_start(const char *url);
bool ota_manager_is_running(void);

#endif // OTA_MANAGER_H
