# System Architecture & Overview

The Modular Vibration Monitor (WVM) Node Firmware is an ESP32-S3-based embedded application designed for high-frequency 3-axis vibration data acquisition, real-time packaging, and high-speed wireless transmission. The node interfaces with an STMicroelectronics IIS3DWB ultra-wideband accelerometer to achieve high-fidelity industrial vibration monitoring.

---

## 1. System Architecture

The firmware utilizes the dual-core topology of the Xtensa LX7 microprocessor inside the ESP32-S3. This design decouples high-frequency physical sensor data ingestion from network stack processing and status telemetry, ensuring zero packet drops during high-throughput UDP streaming.

```mermaid
graph TD
    subgraph Hardware Layer
        IIS3DWB[ST IIS3DWB Accelerometer] -- SPI "10 MHz (Mode 3)" --> ESP32S3[ESP32-S3 MCU]
        LED[Built-in LED GPIO 21]
    end

    subgraph Core 0 [Sensing & DSP]
        AcqEngine[Acquisition Engine]
        SensorTask["sensor_task (Prio 5)"]
        NVS_Cal["NVS Calibration (iis3dwb_cal)"]
    end

    subgraph Core 1 [Networking & Management]
        TxTask["transmission_task (Prio 4)"]
        WiFiMgr[WiFi Manager STA / Static IP]
        MqttMgr[MQTT Manager Client]
        DevMgr[Device Manager / State / PM]
        OtaMgr[OTA Manager HTTPS Client]
        Sched["Scheduler Task (Prio 3)"]
        CmdRouter[Command Router JSON/KV]
    end

    %% Hardware Connections
    IIS3DWB <--> AcqEngine
    ESP32S3 <--> Core0
    ESP32S3 <--> Core1
    WiFiMgr --> LED

    %% Software Inter-core communication
    SensorTask -- "FreeRTOS Queue (fifo_queue)" --> TxTask
    CmdRouter --> DevMgr
    DevMgr --> AcqEngine
    DevMgr --> WiFiMgr
```

### 1.1 Core Assignment Strategy
- **Core 0 (Sensing & DSP)**: Reserved for timing-critical tasks. It runs the sensor polling loop (`sensor_task`), which reads data directly from the sensor FIFO via the SPI bus. By confining sensor acquisitions to Core 0, interrupt latencies from the WiFi and TCP/IP stacks on Core 1 do not affect the sensor data reading window.
- **Core 1 (Networking & Management)**: Handles all network operations (LwIP UDP streaming, MQTT client telemetry, WiFi reconnection loops, and HTTPS OTA firmware updates) and management loops (Command Router, Device Manager state transitions, and Scheduler).

---

## 2. Physical Layout & Pin Configuration

The physical node is built using a **Seeed Studio XIAO ESP32-S3** board connected to the **STMicroelectronics IIS3DWB** accelerometer via a high-speed Serial Peripheral Interface (SPI).

### 2.1 Wiring Pinout Table

| ESP32-S3 GPIO | XIAO Pin Name | IIS3DWB Pin | Signal Name | Description |
| :---: | :---: | :---: | :---: | :--- |
| **GPIO 9** | D10 | MOSI | SDA / SDI | SPI Master Out Slave In |
| **GPIO 8** | D9 | MISO | SDO / SA0 | SPI Master In Slave Out |
| **GPIO 7** | D8 | SCLK | SPC (SCLK) | SPI Serial Clock (10 MHz) |
| **GPIO 3** | D3 | CS | CS | Chip Select (Active Low) |
| **GPIO 21** | D13 | — | LED_BUILTIN | Built-in LED (Active Low: 0=ON, 1=OFF) |
| **3V3** | 3V3 | VDD / VDD_IO | Power | 3.3V System Voltage Supply |
| **GND** | GND | GND | Ground | Common Power & Signal Ground |

> [!NOTE]
> Ensure short signal traces between the ESP32-S3 and the IIS3DWB. High SPI clock rates (10 MHz) are sensitive to trace capacitance, which can introduce signal degradation and communication errors.

---

## 3. UDP Data Streaming Protocol

When the node transitions to the `STREAMING` state, it streams raw acceleration measurements using a UDP raw socket.

### 3.1 Datagram Format
Every UDP datagram is exactly **2063 bytes** long and is structured as a packed binary structure. 

| Byte Offset | Field Name | Size (Bytes) | Data Type | Description |
| :---: | :--- | :---: | :---: | :--- |
| **0 - 3** | `seq` | 4 | `uint32_t` | Monotonically increasing sequence number |
| **4 - 2051** | `data` | 2048 | `int16_t[1024]` | 1024 sequential raw 16-bit signed accelerometer readings |
| **2052 - 2053** | `count` | 2 | `uint16_t` | Count of active samples inside the packet (Constant: `1024`) |
| **2054 - 2061** | `timestamp_us` | 8 | `uint64_t` | Microsecond timestamp from `esp_timer_get_time()` |
| **2062** | `axis` | 1 | `uint8_t` | Active channel character: `0x58` ('X'), `0x59` ('Y'), or `0x5A` ('Z') |

### 3.2 Streaming Mathematics
The IIS3DWB operates at a fixed Output Data Rate (ODR) of **26.7 kHz** ($26667 \text{ Hz}$).
- Each sensor reading represents a $1/26667 \text{ s} \approx 37.5 \text{ }\mu\text{s}$ time slice.
- A single UDP packet accumulates $1024$ samples.
- The time interval required to fill one packet is calculated as:
  $$\Delta t = \frac{1024 \text{ samples}}{26667 \text{ samples/sec}} \approx 0.038399 \text{ sec} \approx 38.4 \text{ ms}$$
- Consequently, the firmware transmits approximately **26 packets per second** over the UDP connection.
- Total network throughput requirement for a single axis:
  $$\text{Throughput} = 2063 \text{ bytes/packet} \times 26.04 \text{ packets/sec} \approx 53.72 \text{ KB/s} \approx 430 \text{ Kbps}$$

> [!TIP]
> The network stack is optimized with a large socket transmission buffer (`SO_SNDBUF` = 32 KB) to prevent system bottlenecks during burst network activity.
