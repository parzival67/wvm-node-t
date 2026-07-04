# Modular Vibration Monitor (WVM) Node Firmware

The WVM Node Firmware is a high-performance, dual-core embedded application designed for the **Seeed Studio XIAO ESP32-S3** board integrated with the **STMicroelectronics IIS3DWB** 3-axis ultra-wideband accelerometer. It leverages FreeRTOS for multitasking, LwIP for high-speed UDP streaming, MQTT for control and status telemetry, and HTTPS for secure over-the-air (OTA) updates.

---

## 1. Directory Structure & Documentation

Detailed technical documentation has been migrated to the `docs/` folder:
- [System Architecture & Overview](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/docs/overview.md): Deep-dive into dual-core task assignment, physical pinouts, and the 2063-byte UDP data packet format.
- [FreeRTOS & Dual-Core Architecture](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/docs/rtos_concepts.md): Technical breakdown of core pinning, task priorities, queues, mutexes, and power management modes.
- [Subsystem Technical Details](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/docs/subsystems_detail.md): Code walk-throughs of system boot, WiFi, MQTT, command dispatching, acquisition loops, power management, scheduling, and OTA mechanisms.
- [Hardware Integration & Sensor Calibration](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/docs/hardware_integration.md): Details on the SPI protocol, DMA memory, self-test limits, and gravity-offset calibration equations.
- [Concepts Knowledge Base](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/docs/knowledge_base.md): Beginner-friendly reference guide explaining core embedded, RTOS, networking, sensor, and power concepts.

---

## 2. Installation & Running

### 2.1 Prerequisites
1. **ESP-IDF Toolchain**: Version `v5.1` or later must be installed and configured. Follow the [Espressif Installation Guide](https://docs.espressif.com/projects/esp-idf/en/stable/esp32/get-started/index.html).
2. **Hardware**:
   - Seeed Studio XIAO ESP32-S3
   - STMicroelectronics IIS3DWB Accelerometer
   - SPI connection wires (refer to the [Pinout Table](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/docs/overview.md#2-physical-layout--pin-configuration)).

### 2.2 Compilation & Flashing
Open your terminal inside the project root directory and execute the following steps:

1. **Set the Target MCU**:
   Configure the build system for the ESP32-S3 microcontroller:
   ```bash
   idf.py set-target esp32s3
   ```
2. **Customize Config Defaults**:
   Open [components/app_core/include/config_defaults.h](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/components/app_core/include/config_defaults.h) and set your default network credentials:
   ```c
   #define DEFAULT_WIFI_SSID "YourWiFiSSID"
   #define DEFAULT_WIFI_PASSWORD "YourWiFiPassword"
   #define DEFAULT_UDP_TARGET_IP "192.168.1.100"
   #define DEFAULT_MQTT_BROKER_URL "mqtt://192.168.1.100:1883"
   ```
3. **Build the Firmware**:
   Compile the application:
   ```bash
   idf.py build
   ```
4. **Flash & Monitor**:
   Connect the XIAO ESP32-S3 to your host computer via USB, locate its COM port, and run:
   ```bash
   idf.py -p COM_PORT flash monitor
   ```
   *(Replace `COM_PORT` with your system's serial port name, e.g. `COM3` on Windows or `/dev/ttyACM0` on Linux).*
   - Use `Ctrl + ]` to exit the ESP-IDF monitor.

### 2.3 Running the Host UDP Receiver
To receive and process the raw vibration datagrams streamed from the node, you can run this Python test script on your host machine:

```python
import socket
import struct

UDP_IP = "0.0.0.0"
UDP_PORT = 12345

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.bind((UDP_IP, UDP_PORT))

print(f"Listening for WVM Node UDP packets on port {UDP_PORT}...")

try:
    while True:
        data, addr = sock.recvfrom(4096)
        if len(data) == 2063:
            # Unpack the 2063-byte binary struct
            # Header: uint32 seq (4B)
            # Body: int16 samples[1024] (2048B)
            # Footer: uint16 count (2B), uint64 timestamp_us (8B), uint8 axis (1B)
            header = struct.unpack("<I", data[:4])
            footer = struct.unpack("<HQB", data[2052:])
            seq = header[0]
            count, timestamp_us, axis_char = footer
            axis = chr(axis_char)
            
            print(f"Packet from {addr[0]}: Seq={seq} | Axis={axis} | Samples={count} | Time={timestamp_us} us")
        else:
            print(f"Received invalid packet length: {len(data)} bytes")
except KeyboardInterrupt:
    print("Receiver stopped.")
finally:
    sock.close()
```

---

## 3. Configuration Guide

System configurations are loaded from NVS during boot. If NVS is empty, defaults from [config_defaults.h](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/components/app_core/include/config_defaults.h) are applied and saved.

### 3.1 NVS Configuration Parameters
The following NVS keys are defined in the `sys_cfg` namespace:

| Config Key | Data Type | Default Value | Description |
| :--- | :---: | :--- | :--- |
| **`wifi_ssid`** | String | `"WINSDC-8"` | Target WiFi Access Point SSID. |
| **`wifi_pass`** | String | `"123456789"` | WiFi Access Point password. |
| **`use_static_ip`**| Boolean | `false` | Set to `true` to enable static IP assignment. |
| **`static_ip`** | String | `"192.168.137.69"` | Static IP address (applied if `use_static_ip` is true). |
| **`gateway_ip`** | String | `"192.168.137.1"` | Network gateway IP. |
| **`netmask`** | String | `"255.255.255.0"` | Network subnet mask. |
| **`udp_ip`** | String | `"192.168.137.1"` | Remote server IP address for raw UDP streaming. |
| **`udp_port`** | UInt16 | `12345` | Remote server UDP port. |
| **`broker`** | String | `"mqtt://192.168.137.1:1883"` | MQTT Broker address. |
| **`idle_to`** | UInt32 | `0` | Inactivity timer (s). If streaming and idle, stops stream (0=off). |
| **`meas_int`** | UInt32 | `0` | Schedule interval in seconds. Triggers automated streams (0=off). |
| **`str_dur`** | UInt32 | `10` | Stream duration in seconds for scheduled runs. |

### 3.2 Modifying Configuration Remotely
You can change parameters on the fly by publishing to the configuration topic:
> **Topic**: `wvm/<machine_id>/config`

- **JSON Format**:
  ```json
  {
    "ssid": "NewSSID",
    "pass": "NewPassword",
    "udp_ip": "192.168.1.150",
    "udp_port": 5000,
    "meas_int": 60,
    "str_dur": 15
  }
  ```
- **Key-Value String Format**:
  `ssid=NewSSID` (or `udp_port=5000`)

> [!WARNING]
> Changing network-related configuration fields (WiFi parameters or MQTT Broker URL) commits the values to flash, but requires a system restart to take effect.

---

## 4. Operation Commands Reference

Send text payloads to the command topic to control the node:
> **Topic**: `wvm/<machine_id>/command`

- **`START [IP:PORT]`**: Starts accelerometer data acquisition and raw UDP streaming. You can optionally override the target endpoint by sending `START 192.168.1.120:9999`.
- **`STOP`**: Stops streaming and returns the node to the low-power `IDLE` state.
- **`SET_FS <2|4|8|16>`**: Configures the accelerometer's Full-Scale measurement range to $\pm 2g$, $\pm 4g$, $\pm 8g$, or $\pm 16g$.
- **`SET_AXIS <X|Y|Z>`**: Selects the active measurement axis to stream.
- **`STATUS`**: Forces the node to publish its status payload immediately.
- **`SELF_TEST`**: Triggers the IIS3DWB's physical self-test sequence. Returns verification diagnostics. Requires the node to be in `IDLE` state.
- **`CALIBRATE`**: Performs an initial self-test, triggers gravity-corrected offset calculations, applies offsets to the registers, and saves them to NVS. Requires the node to be in `IDLE` state.
- **`OTA <URL>`**: Begins a secure HTTPS Over-the-Air firmware update from the specified binary URL (e.g. `OTA https://192.168.1.100:8000/firmware.bin`).

---

## 5. Troubleshooting & Status Indicators

### 5.1 LED Status Signals
The built-in LED (GPIO 21) provides a visual status of the network connection:
- **LED stays Solid ON**: Successfully connected to WiFi and has received an IP address.
- **LED is Blinking (1Hz)**: Searching for the configured Access Point or failed to connect. Check if the SSID and password are correct.

### 5.2 Common Issues & Resolutions
- **Boot Loop with `IIS3DWB not found! (0x00)`**:
  - The ESP32-S3 cannot communicate with the accelerometer. Check the SPI wiring (MOSI, MISO, SCLK, and CS pins) and ensure the sensor has a stable 3.3V power supply.
- **UDP Packets are Dropping**:
  - High-frequency wireless UDP streams are sensitive to network congestion. Ensure your WiFi Router is close to the node, there is minimal signal interference, and the host computer is not blocking incoming UDP packets via a software firewall.
- **Calibration Aborted / Offset Error**:
  - The offset calibration requires the sensor to remain stationary. Keep the node still and flat during the calibration routine. If the node moves during this process, the self-test fails, and the system aborts the calibration run.
