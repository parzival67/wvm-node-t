#ifndef CONFIG_DEFAULTS_H
#define CONFIG_DEFAULTS_H

// ===============================================
// WIFI CONFIGURATION FALLBACKS
// ===============================================
#define DEFAULT_WIFI_SSID "WINSDC-20"
#define DEFAULT_WIFI_PASSWORD "#1A2B3C4D#"

// Network config: if static IP is enabled
#define DEFAULT_WIFI_USE_STATIC false
#define DEFAULT_STATIC_IP "192.168.137.69"
#define DEFAULT_GATEWAY_IP "192.168.137.1"
#define DEFAULT_NETMASK "255.255.255.0"

// ===============================================
// TRANSPORT/STREAMING CONFIGURATION
// ===============================================
#define DEFAULT_UDP_TARGET_IP "192.168.137.1"
#define DEFAULT_UDP_PORT 12345

// ===============================================
// MQTT CONFIGURATION
// ===============================================
#define DEFAULT_MQTT_BROKER_URL "mqtt://192.168.137.1:1883"
#define DEFAULT_PASSKEY "SMPM"
#define DEFAULT_MQTT_USER "wvm_device"
#define DEFAULT_MQTT_PASS "SMPM"
#define MQTT_TOPIC_COMMAND_TEMPLATE "wvm/%s/command"
#define MQTT_TOPIC_STATUS_TEMPLATE "wvm/%s/status"
#define MQTT_TOPIC_CONFIG_TEMPLATE "wvm/%s/config"

// ===============================================
// SCHEDULER CONFIGURATION
// ===============================================
// Auto-sleep: sensor powers down after this many seconds of idle (0 = disabled)
#define DEFAULT_IDLE_TIMEOUT_SEC 0
// Periodic streaming settings (0 = disabled, run strictly by START/STOP
// commands)
#define DEFAULT_MEASUREMENT_INTERVAL_SEC 0
#define DEFAULT_STREAM_DURATION_SEC 0

// ===============================================
// HARDWARE SETTINGS
// ===============================================
#define IIS3DWB_MOSI 9
#define IIS3DWB_MISO 8
#define IIS3DWB_SCLK 7
#define IIS3DWB_CS 3
#define LED_BUILTIN                                                            \
  21 // GPIO21 for XIAO Seeed Studio ESP32S3 (inverted: LOW=on, HIGH=off)

#define CPU_FREQ_MHZ_MAX 240
#define CPU_FREQ_MHZ_MIN 80

#endif // CONFIG_DEFAULTS_H
