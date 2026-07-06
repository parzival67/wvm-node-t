# WVM Node Firmware Concepts Knowledge Base

Welcome to the WVM Node Firmware Knowledge Base. This document is a comprehensive, beginner-friendly reference guide explaining the core hardware, operating system, networking, and sensor concepts used in this project. Whether you are new to embedded systems or looking to understand the technical details under the hood, this guide will walk you through them step-by-step.

---

## 1. Embedded Systems Foundations

An **embedded system** is a dedicated computer system designed to perform specific control, monitoring, or processing tasks. Unlike a general-purpose computer (like a laptop or phone) which runs many different applications, an embedded system runs a single, dedicated application.

### 1.1 Microcontroller (MCU) vs. Microprocessor (MPU)
- **Microprocessor (MPU)**: A CPU (Central Processing Unit) that contains only the processing core. It requires external chips for RAM (memory), flash storage, and input/output control (like in a desktop PC).
- **Microcontroller (MCU)**: A complete "computer on a single chip." It packages the processor core, RAM, ROM/Flash memory, and input/output pins into one physical chip.
  - *In this project*: We use the **Seeed Studio XIAO ESP32-S3**. The ESP32-S3 is a highly integrated MCU containing a dual-core 32-bit Xtensa LX7 processor running up to 240 MHz. It has built-in vector instructions, which make it fast at processing Digital Signal Processing (DSP) mathematical equations, such as fast vibration filtering.

### 1.2 Memory Systems: Flash vs. SRAM
Microcontrollers split their memory into two distinct areas:

```
┌─────────────────────────────────────────┐
│              ESP32-S3 MCU               │
│                                         │
│ ┌────────────────┐   ┌────────────────┐ │
│ │  SRAM (RAM)    │   │  Flash (ROM)   │ │
│ │  - Fast        │   │  - Slow        │ │
│ │  - Volatile    │   │  - Non-Volatile│ │
│ │  - Data Buffers│   │  - Program Code│ │
│ │  - Stack/Heap  │   │  - NVS Config  │ │
│ └────────────────┘   └────────────────┘ │
└─────────────────────────────────────────┘
```

- **SRAM (Static Random-Access Memory)**: 
  - **Characteristics**: Extremely fast, volatile memory. "Volatile" means that when you turn off the power, all data in SRAM is lost.
  - **Usage**: Used to store running variables, stack frames, heap allocations, and active data buffers (like the 1024-sample acceleration packet).
- **Flash Memory (ROM)**: 
  - **Characteristics**: Slower, non-volatile storage. Data written to flash remains there even when the device is powered down. Flash has a limited write life (typically 100,000 write cycles).
  - **Usage**: Stores the compiled binary code (firmware) and persistent user configurations.
- **NVS (Non-Volatile Storage)**: 
  - **Characteristics**: A structured system on top of flash memory that stores data as key-value pairs (similar to a registry or configuration database).
  - **Usage**: Stores settings like WiFi credentials, target IP addresses, and calibration values.
  - **Wear Leveling**: Because flash memory can wear out after too many writes, the NVS driver uses wear-leveling algorithms. It moves data around to different areas of the flash chip to prevent any single spot from wearing out. This is why the firmware only writes to NVS when a user explicitly changes configurations, rather than on every loop cycle.

### 1.3 Direct Memory Access (DMA)
Without DMA, moving data from a peripheral (like SPI) to SRAM requires the CPU to act as a middleman:

```
Programmed I/O (No DMA):
[SPI Bus] ──(Read Byte)──> [CPU Registers] ──(Write Byte)──> [SRAM Buffer]
*CPU is 100% occupied during the transfer*

DMA Enabled:
[SPI Bus] ───────────────────────(DMA Controller)───────────────────────> [SRAM Buffer]
*CPU is free to run other tasks while hardware handles the copy*
```

- **Programmed Input/Output (PIO)**: The CPU reads a byte from the peripheral register, writes it to SRAM, increments the pointer, and repeats. For a 2048-byte transfer at 26.7 kHz, this occupies 100% of the CPU's time, leaving no processing power for networking.
- **DMA Controller**: A separate hardware engine inside the MCU. The CPU configures the DMA controller with a source address (the SPI register), a destination address (the SRAM buffer), and a length. The DMA hardware then transfers the data automatically. Once finished, it triggers an interrupt to notify the CPU.
- **Cache Coherency Challenge**: The ESP32-S3 uses high-speed cache memory to speed up CPU access to SRAM. However, when the DMA controller writes data directly to SRAM, the cache is not aware of the change. If the CPU reads the buffer, it might read stale data from its cache instead of the new data in SRAM.
- **Solution**: The WVM firmware allocates transaction buffers specifically using `MALLOC_CAP_DMA`. This tells the ESP-IDF memory allocator to place the buffers in DMA-capable SRAM and ensures they are aligned with cache line boundaries, preventing cache mismatch corruption.

---

## 2. Serial Communication: The SPI Protocol

A microcontroller needs to communicate with external sensors. One of the fastest ways to transfer high-frequency data is via the **SPI (Serial Peripheral Interface)** protocol.

### 2.1 How SPI Works
SPI is a synchronous, full-duplex, master-slave communication protocol.
- **Synchronous**: The master generates a clock signal to synchronize the sender and receiver.
- **Full-Duplex**: Both devices can send and receive data at the same time. During every clock cycle, a bit is shifted out of the master to the slave, and a bit is shifted out of the slave to the master.

### 2.2 The Four SPI Lines
1. **SCLK (Serial Clock)**: The clock line driven by the Master. It controls the speed of data transmission.
2. **MOSI (Master Out Slave In)**: The data line carrying bits from the MCU to the sensor (e.g. writing registers).
3. **MISO (Master In Slave Out)**: The data line carrying bits from the sensor back to the MCU (e.g. reading acceleration samples).
4. **CS (Chip Select)**: An active-low pin controlled by the Master. When pulled LOW, it activates the target slave sensor. When HIGH, the slave ignores the bus, allowing multiple slaves to share the same MOSI, MISO, and SCLK lines.

### 2.3 Clock Polarity (CPOL) and Phase (CPHA)
SPI has four modes based on the state of the clock line when idle, and which clock edge is used to capture data.

```
CPOL = 1 (Clock Idle High), CPHA = 1 (Data output on rising edge, captured on falling edge)
           ┌───┐   ┌───┐   ┌───┐   ┌───┐
SCLK ──────┘   └───┘   └───┘   └───┘   └────── (Idle High)
     
     ───┬───────┬───────┬───────┬───────┬─────
MOSI    │ Bit 3 │ Bit 2 │ Bit 1 │ Bit 0 │      (Master writes on Rising Edge)
     ───┴───────┴───────┴───────┴───────┴─────
     
     ───┬───────┬───────┬───────┬───────┬─────
MISO    │ Bit 3 │ Bit 2 │ Bit 1 │ Bit 0 │      (Master reads on Falling Edge)
     ───┴───────┴───────┴───────┴───────┴─────
```

- **CPOL = 0**: Clock is low when idle.
- **CPOL = 1**: Clock is high when idle.
- **CPHA = 0**: Data is sampled on the first clock edge (rising if CPOL=0, falling if CPOL=1).
- **CPHA = 1**: Data is sampled on the second clock edge (falling if CPOL=0, rising if CPOL=1).
  - *In this project*: The IIS3DWB requires **SPI Mode 3** (CPOL = 1, CPHA = 1). The clock line is high when idle, and data is captured on the rising edge and output on the falling edge.

### 2.4 High-Speed Bus Integrity (10 MHz)
Operating the SPI bus at 10 MHz ($10 \times 10^6 \text{ Hz}$) allows the system to read 256 samples (each 6 bytes of raw XYZ data) in under 1.2 milliseconds. However, high frequencies are sensitive to physical connection properties:
- **Capacitance**: Long wires behave like capacitors, rounding off the sharp corners of the digital clock pulses and causing read errors. Wires between the ESP32-S3 and IIS3DWB should be kept under 10 cm.
- **Ringing**: Signals can bounce back at the end of the wire, creating signal reflections. Adding small series termination resistors ($22 \text{ }\Omega$ to $47 \text{ }\Omega$) on the SCLK line can damp these reflections.

---

## 3. Real-Time Operating Systems (RTOS)

A standard microcontroller program runs sequentially inside a main loop (`while(1)`). If a function gets blocked (for example, waiting for WiFi to reconnect), all other code stops. A **Real-Time Operating System (RTOS)** solves this by allowing multiple independent blocks of code, called **Tasks**, to run concurrently.

### 3.1 Bare-Metal Superloop vs. RTOS
- **Bare-Metal Superloop**:
  ```c
  void loop() {
      read_sensor();  // If this takes 2ms...
      process_data();
      send_wifi();    // ...and this lags for 100ms...
      blink_led();    // ...this LED blink is delayed by 102ms!
  }
  ```
  In a superloop, a delay in any single function delays the entire system. If the sensor FIFO fills up during a WiFi delay, data is lost.
- **RTOS Tasks**:
  Each task runs independently:
  ```c
  void sensor_task(void *pv) {
      while(1) {
          read_sensor();
          vTaskDelay(pdMS_TO_TICKS(5)); // Sleep 5ms, letting lower tasks run
      }
  }
  void wifi_task(void *pv) {
      while(1) {
          send_wifi(); // Can block for 100ms without affecting sensor_task!
      }
  }
  ```

### 3.2 Preemption & The Tick Interrupt
The RTOS scheduler uses a hardware timer to generate a periodic interrupt called the **System Tick** (configured to 1000 Hz, or every 1ms, in [sdkconfig.defaults](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/sdkconfig.defaults)).
- When the tick occurs, the scheduler interrupts the currently running task, saves its state (CPU registers) to its stack, checks if any higher-priority tasks are ready to run, and performs a **Context Switch** to load the next task.
- If a task of higher priority becomes ready (for example, when an interrupt signals that new sensor data is available), the scheduler suspends the lower-priority task immediately, without waiting for the next system tick.

### 3.3 Symmetric Multiprocessing (SMP) & Core Pinning
The ESP32-S3 contains two independent cores (Core 0 and Core 1).
- Under **SMP**, the FreeRTOS scheduler automatically moves tasks between cores to balance the processing load.
- **Core Pinning** allows you to bind a task to a specific core.
  - *In this project*: We pin `sensor_task` (priority 5) to Core 0. This core is dedicated to reading the SPI bus. We pin `transmission_task` (priority 4) and all WiFi/networking routines to Core 1. This ensures that network traffic spikes or TCP/IP processing delays on Core 1 do not interrupt the sensor polling loop on Core 0.

### 3.4 Inter-Task Communication: Queues
A queue is a thread-safe FIFO buffer managed by the RTOS. It allows tasks to pass data packets safely across cores.
- **Copy-by-Value**: FreeRTOS queues copy the entire data packet into the queue's memory. While copying a 2063-byte packet takes a few CPU cycles, it ensures that once `sensor_task` pushes the packet, it can immediately overwrite its local buffer without corrupting the data being read by `transmission_task`.
- **Non-Blocking Pushes**: When pushing to the queue, `sensor_task` specifies a wait time of 0 (`xQueueSend(fifo_queue, pkt, 0)`). If the network is congested and the queue is full, the task drops the packet immediately instead of waiting, ensuring the sensor loop never blocks.

### 3.5 Mutex Semaphores & Priority Inversion
A Mutex protects a shared resource (like the SPI bus) from concurrent access. However, using Mutexes can lead to a problem called **Priority Inversion**:

```
1. Low-Priority Task C takes the SPI Mutex.
2. High-Priority Task A wakes up and wants the SPI Mutex. It blocks, waiting for Task C.
3. Medium-Priority Task B wakes up. It doesn't need the Mutex, so it preempts Task C and runs.
*Result: Medium-Priority Task B runs while High-Priority Task A is blocked by Task C. Priority is inverted!*
```

- **Priority Inheritance**: To prevent this, FreeRTOS Mutexes implement priority inheritance. When Task A blocks waiting for the Mutex held by Task C, the scheduler temporarily raises Task C's priority to match Task A's priority. This prevents Task B from preempting Task C, allowing Task C to finish, release the Mutex, and return to its original priority so Task A can run.

### 3.6 Task Notifications vs. Semaphores
Task notifications allow a task to wake up another task directly.
- **Performance**: Standard semaphores require allocating a separate control structure in RAM and updating event lists. Task notifications store the event state directly in the target task's structure, making them approximately 45% faster to process and saving about 80 bytes of RAM per instance.

---

## 4. Networking Protocols

To stream high-frequency vibration data wirelessly, the node utilizes the Internet Protocol Suite.

### 4.1 LwIP (Lightweight IP Stack)
LwIP is a lightweight implementation of the TCP/IP suite designed for resource-constrained microcontrollers. It manages the low-level processing of IP headers, netifs, ARP tables, and network packets.

### 4.2 TCP vs. UDP
- **TCP (Transmission Control Protocol)**:
  - **Mechanisms**: Connection-oriented. It performs a 3-way handshake to establish a link. It numbers every packet and requires the receiver to send an acknowledgment (ACK). If a packet is lost, it stops transmission and resends the missing data.
  - **Trade-off**: High reliability, but introduces latency spikes and requires large memory buffers.
- **UDP (User Datagram Protocol)**:
  - **Mechanisms**: Connectionless and "fire-and-forget." It attaches a simple 8-byte header to the payload and transmits it immediately. It does not track delivery, verify receipt, or manage retransmissions.
  - **Trade-off**: Lower reliability, but guarantees minimal latency and zero transmission pauses.
  - *In this project*: We use **UDP** for raw data streaming. Because we stream at 26.7 kHz, a single dropped packet is insignificant compared to the delay that would be caused by pausing the stream to wait for a retransmission.

### 4.3 Sockets & Socket Buffers (`SO_SNDBUF`)
A socket is the software interface used to send and receive data over the network.
- When the firmware calls `sendto()`, LwIP copies the data packet into the socket's output buffer before passing it to the WiFi hardware driver.
- If the network becomes congested, the WiFi driver might be temporarily unable to transmit, causing the output buffer to fill up.
- By enlarging `SO_SNDBUF` to 32 KB, the system can buffer up to 15 packets during network spikes, preventing packet loss at the application layer.

### 4.4 MQTT (Message Queuing Telemetry Transport)
MQTT is a lightweight publish/subscribe protocol designed for low-bandwidth IoT communication.
- **Broker**: The central server that routes messages.
- **Topics**: Hierarchical address strings (e.g. `wvm/WVM_NODE_12AB/status`).
- **Quality of Service (QoS)**: Defines the reliability of message delivery:
  - **QoS 0 (At most once)**: Messages are sent without confirmation. Used for periodic telemetry like RSSI updates.
  - **QoS 1 (At least once)**: Messages are retried until the receiver sends an acknowledgment. Used for critical control commands (like START/STOP).
  - **QoS 2 (Exactly once)**: A four-step handshake ensures the message is delivered exactly once. Not used in this project due to high resource overhead.

### 4.5 HTTPS OTA & ESP32 Partition Slots
**OTA (Over-The-Air)** updates allow you to flash new firmware to the microcontroller wirelessly.
- **HTTPS**: Encrypts the download stream and verifies the server's identity to prevent unauthorized firmware installations.
- **Partition Table**: The flash memory is divided into virtual partitions:

```
┌─────────────────────────────────────────────────────────────────────────┐
│                           ESP32-S3 Flash Memory                         │
│                                                                         │
│ ┌────────────┬───────────┬───────────┬───────────┬───────────┬────────┐ │
│ │ Bootloader │ Partition │   NVS     │  Factory  │   OTA 0   │ OTA 1  │ │
│ │            │   Table   │  Config   │ App Slot  │ App Slot  │App Slot│ │
│ └────────────┴───────────┴───────────┴───────────┴───────────┴────────┘ │
└─────────────────────────────────────────────────────────────────────────┘
```

- **OTA State Machine**:
  1. The node boots from the **Factory** slot or the active OTA slot (e.g., **OTA 0**).
  2. During an update, the new binary is written to the passive slot (**OTA 1**).
  3. The bootloader marks **OTA 1** as the boot target and reboots the device.
  4. On reboot, the new firmware must call `esp_ota_mark_app_valid_cancel_rollback()`. If the new firmware crashes before calling this function, the bootloader automatically rolls back and boots from the previous working slot on the next restart.

---

## 5. Sensor Technology & Signal Processing (IIS3DWB)

The STMicroelectronics IIS3DWB is an ultra-wideband 3-axis digital accelerometer.

### 5.1 MEMS Technology
- **Micro-Electro-Mechanical Systems (MEMS)**: The sensor contains tiny physical structures etched onto a silicon chip. These structures consist of movable mass suspended by silicon springs between fixed fingers, forming a differential capacitor.
- When the sensor experiences acceleration, the mass moves, changing the capacitance. The sensor's internal ASIC converts this change into a 16-bit digital value.

### 5.2 Accelerometer Specifications
- **$g$-Force**: The unit of acceleration. $1g$ is the acceleration due to gravity at the Earth's surface ($\approx 9.81 \text{ m/s}^2$).
- **$mg$ (milli-g)**: $1/1000$th of a $g$. At rest on a flat surface, the Z-axis of the sensor reads approximately $+1000\text{ mg}$ due to gravity, while the X and Y axes read $0\text{ mg}$.
- **Output Data Rate (ODR)**: How often the sensor takes a measurement. The IIS3DWB operates at a fixed ODR of **26.7 kHz** ($26667 \text{ Hz}$).
- **Flat Frequency Response (6.3 kHz)**: The frequency range over which the sensor's measurement sensitivity remains accurate within $\pm 3\text{ dB}$. This wide bandwidth is required to capture high-frequency vibration signatures, such as bearing defects, which are invisible to standard low-frequency sensors.
- **Spectral Noise Density ($75\text{ }\mu\text{g}/\sqrt{\text{Hz}}$)**: Specifies the sensor's noise floor. To calculate the root-mean-square (RMS) noise over a given bandwidth ($f$):
  $$\text{Noise}_{\text{RMS}} = \text{Noise Density} \times \sqrt{f}$$
  For a 6.3 kHz bandwidth:
  $$\text{Noise}_{\text{RMS}} = 75\text{ }\mu\text{g} \times \sqrt{6300} \approx 5953\text{ }\mu\text{g} \approx 5.95\text{ mg}$$
  This low noise floor allows the sensor to detect very small structural vibrations.

### 5.3 Hardware FIFO Modes
The accelerometer contains a 512-sample First-In, First-Out (FIFO) buffer. The firmware configures the FIFO mode dynamically:
- **Bypass Mode**: The FIFO is disabled. The sensor only updates its output registers with the latest single sample. Used during calibration and self-test routines where we need individual, sequential readings.
- **Stream Mode**: The FIFO is enabled. The sensor writes data continuously to the buffer. If the buffer fills up before the MCU reads it, the sensor overwrites the oldest samples to keep the buffer current.
- **FIFO Watermark**: A threshold register. When the number of samples in the FIFO exceeds this value (configured to 256 in the firmware), it triggers an interrupt or status flag. This allows the MCU to read data in bursts, reducing bus overhead.

### 5.4 Hardware Offset Registers
Accelerometers can have small measurement offsets caused by assembly stresses or soldering heat.
- The IIS3DWB contains dedicated hardware offset registers (`X_OFS_USR`, `Y_OFS_USR`, `Z_OFS_USR`).
- When calibration is run, the firmware calculates these offsets and writes them to the registers.
- Once enabled, the sensor's internal digital signal processor applies these corrections to the raw data *before* it is written to the FIFO, ensuring the streamed values are accurate.

---

## 6. Power Management Concepts

To support battery-powered operations, the firmware utilizes several power-saving features.

### 6.1 Dynamic Frequency Scaling (DFS)
The CPU's power consumption is proportional to its clock frequency.
- **Dynamic Frequency Scaling**: The OS adjusts the CPU clock frequency automatically based on workload.
- **During IDLE**: The CPU frequency drops to 80 MHz, reducing current draw.
- **During STREAMING**: The CPU clock increases to 240 MHz to handle the high network throughput.

### 6.2 Light Sleep & Tickless Idle
- **Light Sleep**: A low-power state where the CPU, digital peripherals, and RF transmitters are clock-gated or powered down. Internal RAM contents are preserved, allowing the system to resume immediately without rebooting.
- **Tickless Idle**: In a standard operating system, the periodic tick interrupt (running 1000 times per second) wakes the CPU constantly, preventing it from entering light sleep. Tickless idle disables the tick interrupt when all tasks are blocked. The system calculates the duration until the next task needs to run, configures a hardware timer to wake the CPU, and enters light sleep, reducing the power draw from $\approx 80\text{ mA}$ to $< 3\text{ mA}$.

### 6.3 WiFi Power Save Modes
- **`WIFI_PS_MIN_MODEM`**: The WiFi radio enters a low-power state between DTIM (Delivery Traffic Indication Message) beacons transmitted by the Access Point. The AP buffers incoming packets and transmits them only when the node wakes up to receive the beacon, reducing idle power consumption.
- **`WIFI_PS_NONE`**: Disables WiFi power saving. The radio remains fully powered to minimize latency and maximize throughput, which is required during active streaming.
