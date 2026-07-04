# Subsystem Technical Details

This document provides a detailed walkthrough of each component in the WVM Node Firmware. It covers the logic, configuration parameters, state management, and implementation details of each subsystem.

---

## 1. System Boot & Initialization Sequence

The entry point of the firmware is located in [main.c](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/main/main.c). The `app_main` function executes a sequential startup procedure before yielding execution to an idle background loop.

```mermaid
chronology
    title System Startup Sequence
    1823: NVS Initialization : Initialize flash storage partition via nvs_flash_init()
    1824: Configuration Load : Read device_config_t from NVS or apply hardcoded fallbacks
    1825: WiFi Setup : Set up STA mode, configure IP (DHCP/Static), start reconnection task
    1826: MQTT Setup : Connect to broker, register message router handlers, start status publisher
    1827: Sensor Init : Initialize SPI bus, detect IIS3DWB (0x7B WHO_AM_I), load offsets
    1828: Device Manager : Enable Power Management, DFS, Light Sleep, WiFi power save
    1829: Scheduler Init : Start periodic scheduling task
    1830: Idle Loop : Yield main thread to low-power delays
```

---

## 2. NVS Configuration Subsystem

The configuration subsystem in [nvs_config.h](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/components/app_core/include/nvs_config.h) and [nvs_config.c](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/components/app_core/src/nvs_config.c) manages the persistence of operational variables in the ESP32-S3's internal flash memory.

### 2.1 Configuration Namespace
All configurations are stored within the standard `sys_cfg` NVS partition namespace.

### 2.2 Data Structure (`device_config_t`)
```c
typedef struct {
    char wifi_ssid[64];              // Target AP SSID
    char wifi_pass[64];              // Target AP Password
    bool use_static_ip;              // Flag: Enable static IP config instead of DHCP
    char static_ip[64];              // Static IP string (e.g. "192.168.137.69")
    char gateway_ip[64];             // Gateway IP address
    char netmask[64];                // Subnet mask
    char udp_target_ip[64];          // Target IP for raw acceleration data packets
    uint16_t udp_port;               // Target port for raw acceleration data packets
    char mqtt_broker_url[64];        // MQTT URI (e.g. "mqtt://192.168.137.1:1883")
    uint32_t idle_timeout_sec;       // Inactivity timeout to auto-stop stream (0 = disabled)
    uint32_t measurement_interval_sec; // Periodic measurement period (0 = disabled)
    uint32_t stream_duration_sec;    // Duration of periodic streams in seconds
    char machine_id[64];             // Unique system identifier
} device_config_t;
```

### 2.3 Operations
- **`nvs_config_load_defaults()`**: Fills `g_device_config` with settings defined in [config_defaults.h](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/components/app_core/include/config_defaults.h). It automatically generates a unique `machine_id` by reading the factory-programmed MAC address of the WiFi STA interface and formatting it as:
  $$\text{machine\_id} = \text{"WVM\_NODE\_[MAC\_HEX\_STRING]"}$$
- **`nvs_config_load()`**: Opens the `sys_cfg` partition in read-only mode and retrieves any modified values, overlaying them onto the defaults.
- **`nvs_config_save(device_config_t *cfg)`**: Saves a modified configuration structure to NVS, committing changes immediately.

---

## 3. WiFi Manager

The WiFi Manager in [wifi_manager.c](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/components/app_core/src/wifi_manager.c) manages AP connectivity, IP assignment, and connection monitoring.

### 3.1 Connection Event Handler
The WiFi manager registers an event callback on `WIFI_EVENT` and `IP_EVENT` bases:
- **`WIFI_EVENT_STA_DISCONNECTED`**: Sets the connection state to offline, turns the status LED OFF (high state), logs the disconnection reason code, and signals the reconnect task.
- **`IP_EVENT_STA_GOT_IP`**: Sets the connection state to online, turns the status LED ON (low state), and retrieves the assigned IP address.

### 3.2 Status LED Indicator (GPIO 21)
The Seeed Studio XIAO ESP32-S3 contains a built-in user LED connected to GPIO 21. It uses active-low logic:
- **Connected**: Output set to `0` (LED stays Solid ON).
- **Disconnected**: The reconnect loop alternates the GPIO output between `0` and `1` in a 500ms cycle (5 blinks total, taking 5 seconds), signaling that the device is offline.

### 3.3 Static IP Configuration
If `use_static_ip` is set to `true`:
1. The default DHCP client is stopped using `esp_netif_dhcpc_stop()`.
2. The user-defined static IP, gateway, and netmask are written to the netif structure via `esp_netif_set_ip_info()`.
3. The Primary DNS Server (`ESP_NETIF_DNS_MAIN`) is set to match the gateway IP.

### 3.4 WiFi Power Save
WiFi Power Save is toggled dynamically:
- **`WIFI_PS_MIN_MODEM`**: Enabled during `IDLE` state. The radio powers down during DTIM beacons, reducing power consumption.
- **`WIFI_PS_NONE`**: Enabled during `STREAMING` state. This disables power saving, ensuring maximum network throughput and low latency.

---

## 4. MQTT Manager

The MQTT Manager in [mqtt_manager.c](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/components/app_core/src/mqtt_manager.c) provides command and telemetry links with a central broker.

### 4.1 Topic Scheme
The manager interpolates the device's `machine_id` during initialization to construct three unique topics:
- **Command Topic**: `wvm/<machine_id>/command` (Node subscribes to receive commands)
- **Config Topic**: `wvm/<machine_id>/config` (Node subscribes to receive remote configurations)
- **Status Topic**: `wvm/<machine_id>/status` (Node publishes status updates)

### 4.2 Status Publishing Schema
A low-priority task `mqtt_status_task` publishes a JSON payload to the status topic every 10 seconds:
```json
{
  "state": "IDLE|STREAMING",
  "rssi": -65,
  "ip": "192.168.137.69"
}
```
If an OTA firmware update is running, the OTA manager publishes progress updates using this schema:
```json
{
  "state": "OTA_UPDATING",
  "rssi": -65,
  "ip": "192.168.137.69",
  "progress": 45
}
```

---

## 5. Command Router

The Command Router in [command_router.c](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/components/app_core/src/command_router.c) processes payloads received from subscribed MQTT topics.

### 5.1 Remote Commands (`wvm/<machine_id>/command`)
The router matches the incoming string against supported commands:
1. **`START [IP:PORT]`**: Transitions the node to the `STREAMING` state. Optionally overrides the target UDP server coordinates.
2. **`STOP`**: Stops streaming and returns the node to the `IDLE` state.
3. **`SET_FS <2|4|8|16>`**: Sets the IIS3DWB full-scale range in $g$.
4. **`SET_AXIS <X|Y|Z>`**: Selects the active accelerometer channel.
5. **`STATUS`**: Triggers an immediate MQTT status publish.
6. **`SELF_TEST`**: Triggers the sensor self-diagnostic sequence (requires `IDLE` state).
7. **`CALIBRATE`**: Performs sensor self-test and gravity-offset calibration (requires `IDLE` state).
8. **`OTA <URL>`**: Initiates an over-the-air firmware download from the target HTTPS URL.

### 5.2 Remote Configurations (`wvm/<machine_id>/config`)
The config router accepts configuration payloads in two formats:
- **Key-Value String**: A string containing `key=value` (e.g. `ssid=MyWiFi`).
- **Structured JSON**:
  ```json
  {
    "ssid": "MyWiFi",
    "pass": "SecretPass",
    "broker": "mqtt://192.168.1.100:1883",
    "udp_ip": "192.168.1.100",
    "udp_port": 12345,
    "meas_int": 60,
    "str_dur": 10,
    "idle_to": 30
  }
  ```
Updating network parameters saves the settings to NVS, but requires a system restart to apply.

---

## 6. Acquisition Engine

The Acquisition Engine in [acquisition.c](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/components/app_core/src/acquisition.c) manages the sensor data pipeline, SPI communications, and raw UDP streaming.

### 6.1 Initialization
- Initializes the physical SPI master driver on `SPI2_HOST` at 10 MHz.
- Detects the IIS3DWB accelerometer by verifying that register `WHO_AM_I` (0x0F) matches the expected value of `0x7B`.
- Configures default register settings and loads calibration offsets.
- Allocates `fifo_queue` (32 slots) and spawns `sensor_task` and `transmission_task`.

### 6.2 Data Flow Logic
```
[IIS3DWB Hardware FIFO]
         │
         ▼ (Burst read when level >= 128 samples)
[sensor_task (Core 0)]
         │
         ▼ (Accumulate 1024 samples for active axis)
[fifo_packet_t (Double Buffered)]
         │
         ▼ (Push to fifo_queue)
[transmission_task (Core 1)]
         │
         ▼ (sendto over Raw UDP Socket)
[Target UDP Client]
```

- **`sensor_task`**: Polls the sensor's FIFO status via `iis3dwb_fifo_status_get()`. When the FIFO contains at least 128 samples, it performs a burst SPI read. The active axis is isolated and accumulated into a 1024-sample array.
- **Double Buffering**: To prevent write conflicts during queue pushes, `sensor_task` manages two packet buffers (`pkt_buf[2]`). It fills one buffer while the other is in transit, toggling between them using `pkt_idx ^= 1`.
- **Overrun Recovery**: If the hardware sensor sets the `fifo_ovr` flag, the engine:
  1. Increments `g_fifo_overrun_count`.
  2. Sets the sensor FIFO mode to `BYPASS` to stop acquisition and flush the hardware buffer.
  3. Resets FIFO mode to `STREAM` to resume streaming.
  4. Resets the software accumulation buffer.

---

## 7. Device Manager

The Device Manager in [device_manager.c](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/components/app_core/src/device_manager.c) manages power configurations and coordinates operational states.

### 7.1 State Machine
The firmware transitions between two states:
- **`DEVICE_STATE_IDLE`**:
  - WiFi Power Save is enabled (`WIFI_PS_MIN_MODEM`).
  - CPU Power Management is enabled (allowing DFS down to 80 MHz and automatic light sleep).
  - The physical sensor is powered down (`ODR_OFF`).
- **`DEVICE_STATE_STREAMING`**:
  - WiFi Power Save is disabled (`WIFI_PS_NONE`).
  - CPU is locked at 240 MHz.
  - The physical sensor is configured to 26.7 kHz stream mode.

### 7.2 Idle Inactivity Monitor
The `idle_monitor_task` runs every 5 seconds. If the device is streaming and `idle_timeout_sec > 0`, it compares the current time with the timestamp of the last SPI activity. If it exceeds the threshold, the manager stops acquisition to conserve power.

---

## 8. Scheduler Subsystem

The Scheduler in [scheduler.c](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/components/app_core/src/scheduler.c) enables autonomous periodic acquisition.

- Runs `scheduler_task` (priority 3).
- If `measurement_interval_sec > 0` and `stream_duration_sec > 0`:
  1. The task blocks for the scheduled interval.
  2. It waits for the WiFi connection to recover if disconnected.
  3. It starts streaming by calling `device_manager_start_streaming()`.
  4. It delays for the configured streaming duration.
  5. It stops streaming by calling `device_manager_stop_streaming()`.

---

## 9. OTA Manager

The OTA Manager in [ota_manager.c](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/components/app_core/src/ota_manager.c) handles firmware updates.

- Spawns `ota_update_task` (priority 5, 8 KB stack) on Core 1 when triggered.
- Uses ESP-IDF's `esp_https_ota` library to download and flash the new binary.
- Publishes download progress (0% to 100%) to the MQTT status topic.
- On success: Calls `esp_https_ota_finish()`, publishes `OTA_DONE`, and reboots the CPU after 1 second.
- On failure: Aborts the process, publishes `OTA_FAILED`, and deletes the task to free memory.
