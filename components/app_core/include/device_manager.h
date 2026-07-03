#ifndef DEVICE_MANAGER_H
#define DEVICE_MANAGER_H

#include <stdbool.h>
#include <stdint.h>

typedef enum {
    DEVICE_STATE_IDLE,
    DEVICE_STATE_STREAMING
} device_state_t;

void device_manager_init(void);
device_state_t device_manager_get_state(void);
const char* device_manager_get_state_string(void);

void device_manager_start_streaming(const char *target_ip, uint16_t target_port);
void device_manager_stop_streaming(void);

#endif // DEVICE_MANAGER_H
