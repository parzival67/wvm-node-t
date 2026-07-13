#ifndef NVS_CONFIG_H
#define NVS_CONFIG_H

#include <stdbool.h>
#include <stdint.h>

#define CONFIG_STR_MAX_LEN 64

typedef struct {
    char wifi_ssid[CONFIG_STR_MAX_LEN];
    char wifi_pass[CONFIG_STR_MAX_LEN];
    bool use_static_ip;
    char static_ip[CONFIG_STR_MAX_LEN];
    char gateway_ip[CONFIG_STR_MAX_LEN];
    char netmask[CONFIG_STR_MAX_LEN];
    char udp_target_ip[CONFIG_STR_MAX_LEN];
    uint16_t udp_port;
    char mqtt_broker_url[CONFIG_STR_MAX_LEN];
    uint32_t idle_timeout_sec;
    uint32_t measurement_interval_sec;
    uint32_t stream_duration_sec;
    char passkey[CONFIG_STR_MAX_LEN];
    char mqtt_user[CONFIG_STR_MAX_LEN];
    char mqtt_pass[CONFIG_STR_MAX_LEN];
    char machine_id[CONFIG_STR_MAX_LEN];
} device_config_t;

extern device_config_t g_device_config;

void nvs_config_init(void);
void nvs_config_load_defaults(void);
void nvs_config_load(void);
void nvs_config_save(const device_config_t *cfg);

#endif // NVS_CONFIG_H
