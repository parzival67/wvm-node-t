# FreeRTOS & Dual-Core Architecture

The WVM Node Firmware is built on top of ESP-IDF's FreeRTOS implementation, utilizing a Symmetric Multiprocessing (SMP) configuration on the dual-core Xtensa LX7 processor. This document details the RTOS concepts employed in the firmware, explaining their implementation and design rationale.

---

## 1. Task Scheduling & Symmetric Multiprocessing (SMP)

The ESP32-S3 contains two independent cores: **Core 0** (PRO_CPU) and **Core 1** (APP_CPU). By default, the FreeRTOS scheduler can run tasks on either core. To guarantee deterministic data acquisition, the firmware uses **Core Pinning** via `xTaskCreatePinnedToCore`.

```mermaid
matrix
    Core 0 (Sensing Core)                 | Core 1 (Networking/Mgmt Core)
    --------------------------------------|--------------------------------------
    sensor_task (Prio 5)                  | transmission_task (Prio 4)
    [SPI Reads, FIFO Polling, Packetizing]| [LwIP Socket Send, UDP Transport]
                                          | scheduler_task (Prio 3)
                                          | mqtt_status_task (Prio 2)
                                          | idle_monitor_task (Prio 2)
                                          | wifi_reconnect_task (Prio 1)
```

### 1.1 Decoupling Philosophy
- **Physical Sensing (Core 0)**: High-speed sensor polling is sensitive to jitter. If the sensor reading is delayed, the IIS3DWB's hardware FIFO will overrun, leading to data loss. Core 0 is dedicated to running `sensor_task`.
- **Wireless Networking (Core 1)**: WiFi and TCP/IP stack operations generate frequent, unpredictable hardware interrupts that block CPU execution. Routing all network tasks to Core 1 shields Core 0 from these interrupts, ensuring timing-critical SPI transactions are completed without delay.

---

## 2. Task Architecture & Priorities

FreeRTOS schedules tasks based on strict priority-based preemption. Tasks with higher priority run immediately, preempting lower-priority tasks.

The WVM firmware configures task priorities to manage resource allocation:

| Task Name | Core | Priority | Functional Role | Execution Characteristics |
| :--- | :---: | :---: | :--- | :--- |
| **`sensor_task`** | 0 | 5 | Reads sensor data over SPI and builds packets. | Runs in a fast polling loop. Sleeps for 5ms if FIFO level < 128 samples to yield CPU. |
| **`ota_update_task`** | 1 | 5 | Downloads and installs OTA updates. | Spawns dynamically on demand. High priority ensures update completes without watchdog resets. |
| **`transmission_task`**| 1 | 4 | Pulls packets from `fifo_queue` and sends via UDP. | Blocks indefinitely on the queue, wakes up instantly when a packet is pushed. |
| **`scheduler_task`** | 1 | 3 | Schedules periodic measurements. | Mostly blocked in `vTaskDelay`. Wakes up to trigger/stop acquisition. |
| **`mqtt_status_task`** | 1 | 2 | Publishes device telemetry to MQTT. | Periodic loop running every 10 seconds. |
| **`idle_monitor_task`**| 1 | 2 | Monitors streaming activity for idle timeouts. | Checks elapsed time since last activity every 5 seconds. |
| **`wifi_reconnect_task`**| 1 | 1 | Monitors WiFi connection; reconnects if dropped. | Runs every 5 seconds. Uses LED blinking delays to limit retry rate. |

---

## 3. Inter-Task Communication (FreeRTOS Queues)

A FreeRTOS Queue is a thread-safe FIFO buffer that allows tasks to pass data packets safely across cores. The firmware communicates between Core 0 and Core 1 using `fifo_queue`.

```
[Core 0: sensor_task]  ===>  [fifo_queue (32 slots)]  ===>  [Core 1: transmission_task]
(SPI Burst Read)             (Thread-Safe FIFO Buffer)       (Raw UDP sendto)
```

### 3.1 Design Details
- **Queue Size**: Configured with a depth of 32 slots (`xQueueCreate(32, sizeof(fifo_packet_t))`).
- **Data Transfer (By Value)**: FreeRTOS queues copy data *by value*. When `sensor_task` calls `xQueueSend`, the 2063-byte packet is copied directly into the queue's pre-allocated memory inside the FreeRTOS heap. This design avoids pointer ownership issues and prevents race conditions.
- **Non-Blocking Write**: `sensor_task` writes to the queue with a timeout of `0` (`xQueueSend(fifo_queue, pkt, 0)`). If the network is congested and the queue fills up, the write fails immediately and the packet is dropped, preventing the sensor thread from blocking and causing a sensor FIFO overrun.
- **Blocking Read**: `transmission_task` reads from the queue with a 100ms timeout (`xQueueReceive(fifo_queue, &pkt, pdMS_TO_TICKS(100))`). When no data is streaming, the task enters a blocked state, consuming zero CPU cycles.

---

## 4. Synchronization (Mutex Semaphores)

A Mutex (Mutual Exclusion) is a binary semaphore used to manage access to a shared resource. The WVM firmware protects the physical SPI bus using `spi_mutex` in [iis3dwb_port.c](file:///d:/docs/PROJECTS/WVM/firmware/wvm-node-t/components/iis3dwb/iis3dwb_port.c).

### 4.1 Bus Protection
The SPI bus is shared between:
1. `sensor_task` (regular high-speed data reads).
2. The main thread / MQTT threads (performing on-demand configurations like `SET_FS`, or triggering `SELF_TEST` and `CALIBRATE`).

Without locking, if `sensor_task` starts an SPI transaction while an MQTT thread is writing to a configuration register, the SPI signals would overlap, corrupting the transfer.

Before executing a read or write transaction, the driver calls:
```c
if (xSemaphoreTake(spi_mutex, portMAX_DELAY) == pdTRUE) {
    // Perform SPI transactions safely...
    xSemaphoreGive(spi_mutex);
}
```
Using `portMAX_DELAY` blocks the calling task indefinitely until the bus is free, ensuring safe, serial access.

---

## 5. Direct Task Notifications

Task Notifications are a lightweight, fast alternative to binary semaphores, allowing one task to unblock another directly.

When streaming starts, `device_manager` notifies the sensor task to wake up:
```c
// In acquisition_start_streaming:
if (sensor_task_handle != NULL) {
    xTaskNotifyGive(sensor_task_handle);
}
```
Inside the `sensor_task` loop:
```c
if (!streaming_enabled || !wifi_manager_is_connected()) {
    accum_count = 0;
    // Block until notified or until 200ms timeout
    ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(200));
    continue;
}
```
Using direct notifications bypasses the memory overhead of a separate semaphore, improving response time when initiating acquisition.

---

## 6. Power Management & Tickless Idle

To conserve energy, the firmware utilizes ESP-IDF's Power Management (PM) library in conjunction with FreeRTOS.

### 6.1 Tickless Idle (`CONFIG_FREERTOS_USE_TICKLESS_IDLE`)
The FreeRTOS scheduler periodically generates a "tick interrupt" to increment the system time and switch tasks. By default, this interrupt wakes the CPU up to 1000 times per second (configured by `CONFIG_FREERTOS_HZ=1000`), preventing the CPU from entering low-power sleep states.
- Enabling **Tickless Idle** allows the FreeRTOS scheduler to stop the tick interrupt when all tasks are blocked. The system calculates the delay until the next task needs to run, configures a hardware timer to wake the CPU at that exact moment, and lets the CPU enter a sleep state in the meantime.

### 6.2 Dynamic Frequency Scaling (DFS) & Light Sleep
The device manager configures power management during initialization:
```c
esp_pm_config_t pm_config = {
    .max_freq_mhz = 240, // Lock at 240 MHz under load
    .min_freq_mhz = 80,  // Scale down to 80 MHz during idle
    .light_sleep_enable = true, // Allow automatic light sleep during tickless periods
};
esp_pm_configure(&pm_config);
```
- **During IDLE**: The CPU frequency automatically drops to 80 MHz. When all tasks are blocked, the ESP32-S3 enters **Light Sleep**, powering down the RF transmitters and internal CPU components. Power draw drops from $\approx 80\text{ mA}$ to $< 3\text{ mA}$.
- **During STREAMING**: The `sensor_task` and `transmission_task` require constant processing. The power management system automatically scales the CPU to 240 MHz. In addition, the device manager disables WiFi Power Save (`WIFI_PS_NONE`) to minimize packet latency.
