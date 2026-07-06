# Hardware Integration & Sensor Calibration

This document details the hardware interface protocols and sensor-level algorithms implemented in the WVM Node Firmware for the STMicroelectronics IIS3DWB accelerometer.

---

## 1. SPI Interface & Protocol Configuration

The ESP32-S3 communicates with the IIS3DWB accelerometer using a high-speed Serial Peripheral Interface (SPI).

### 1.1 SPI Configuration Parameters
The bus is configured during system boot with the following parameters:
- **SPI Mode 3**: Clock Polarity (CPOL) = 1, Clock Phase (CPHA) = 1. The clock line is high when idle, and data is captured on the rising edge and output on the falling edge of the clock signal.
- **Clock Frequency**: 10 MHz ($10 \times 10^6 \text{ Hz}$).
- **Command Structure**:
  - The first byte of each transaction is a header containing the register address and a read/write indicator.
  - Bit 0 (MSB) determines read or write direction: `1` for READ, `0` for WRITE.
  - Bits 1–7 contain the target 7-bit register address.

```
SPI Write Header: [0][A6][A5][A4][A3][A2][A1][A0]
SPI Read Header:  [1][A6][A5][A4][A3][A2][A1][A0]
```

### 1.2 Direct Memory Access (DMA) & Pre-allocated Buffers
ESP32-S3 utilizes cache lines to speed up memory access. However, cache memory is not coherent with peripheral DMA operations. If a buffer is declared on the stack or in standard SRAM, the hardware DMA might write data to it without updating the CPU cache, leading to data corruption.

To prevent this:
- The driver allocates transaction buffers (`spi_tx_buf` and `spi_rx_buf`) in DMA-capable SRAM (`MALLOC_CAP_DMA`).
- A dedicated Mutex semaphore (`spi_mutex`) serializes access to these shared buffers, preventing concurrent SPI transactions from overlapping or corrupting data.

---

## 2. IIS3DWB Sensor Register Configurations

The firmware configures specific registers in the IIS3DWB to optimize it for high-frequency vibration logging:

| Register Name | Address | Configured Value | Description / Functionality |
| :--- | :---: | :---: | :--- |
| **`WHO_AM_I`** | `0x0F` | `0x7B` | Read-only device identifier used during boot to verify hardware connection. |
| **`CTRL1_XL`** | `0x10` | ODR dependent | Sets the output data rate (ODR). Set to `0xA0` (26.7 kHz) during streaming, and `0x00` (Power Down) during idle. |
| **`CTRL3_C`** | `0x12` | `0x01` | Enables software reset and configures register increments. |
| **`CTRL8_XL`** | `0x17` | `0x02` | Configures filter paths. Enables the user offset block. |
| **`FIFO_CTRL1`** | `0x07` | `0x00` | Sets the FIFO watermark level (Low byte). |
| **`FIFO_CTRL2`** | `0x08` | `0x01` | Sets the FIFO watermark level (High byte) to 256. |
| **`FIFO_CTRL3`** | `0x09` | `0x0A` | Batches accelerometer data at 26.7 kHz. |
| **`FIFO_CTRL4`** | `0x0A` | `0x06` | Sets FIFO mode to `STREAM` (continuous overwrite of old data). |

---

## 3. Sensor Self-Test (ST) Sequence

The self-test sequence verifies that the accelerometer's internal mechanical and electrical components are functioning correctly. It uses electrostatic forces to simulate physical acceleration on the sensor proof mass.

```mermaid
graph TD
    Start[Trigger SELF_TEST Command] --> SetScale[Set FS = ±4g, BDU = 1]
    SetScale --> DisableST[Disable Self-Test registers]
    DisableST --> Stable1[Discard 10 samples]
    Stable1 --> Avg1[Average 5 samples -> Baseline]
    Avg1 --> EnableST[Enable Positive Self-Test Stimulation]
    EnableST --> Stable2[Discard 10 samples]
    Stable2 --> Avg2[Average 5 samples -> Stimulated]
    Avg2 --> CompDiff["Compute Delta = abs(Stimulated - Baseline)"]
    CompDiff --> CheckLimits["Is Delta between 800 and 3200 mg?"]
    CheckLimits -- Yes --> Pass[Result: PASS]
    CheckLimits -- No --> Fail[Result: FAIL]
    Pass --> Restore[Disable ST & Restore original config]
    Fail --> Restore
```

### 3.1 Mathematical Limits (AN5444)
According to the IIS3DWB application note (AN5444), the sensor passes the self-test if the absolute change ($\Delta$) in acceleration for all three axes falls within the defined limits:
$$800 \text{ mg} \le \Delta_x \le 3200 \text{ mg}$$
$$800 \text{ mg} \le \Delta_y \le 3200 \text{ mg}$$
$$800 \text{ mg} \le \Delta_z \le 3200 \text{ mg}$$

---

## 4. Gravity-Corrected Offset Calibration

To compensate for mounting misalignment, the firmware performs a gravity-corrected calibration procedure while the node is at rest. This process calculates physical offset values and writes them to the sensor's internal calibration registers.

### 4.1 Calibration Steps
1. **Disable Offsets**: Set `USR_OFF_ON_OUT` in register `CTRL7_G` to `0` to bypass any existing offset values.
2. **Warm-up**: Discard the first 20 samples to allow the sensor's analog filters to stabilize.
3. **Averaging**: Read and average 50 consecutive samples on all three axes ($Mean_x$, $Mean_y$, and $Mean_z$).
4. **Calculate Offsets**:
   Assuming the sensor is placed on a flat, horizontal surface with the Z-axis pointing straight up, the expected gravitational acceleration is:
   $$\text{Expected} = [0 \text{ mg}, 0 \text{ mg}, 1000 \text{ mg}]$$
   The offsets required to correct the measurements are calculated as:
   $$\text{Offset}_x = -Mean_x$$
   $$\text{Offset}_y = -Mean_y$$
   $$\text{Offset}_z = -(Mean_z - 1000 \text{ mg})$$

### 4.2 Scale Weight Selection
The IIS3DWB stores offsets as 8-bit signed integers. The firmware adjusts the register weight depending on the magnitude of the largest calculated correction:
- If $\max(|\text{Offset}_x|, |\text{Offset}_y|, |\text{Offset}_z|) \le 127 \text{ mg}$:
  - The weight is set to **$1 \text{ mg/LSB}$** (`IIS3DWB_LSb_1mg` in `CTRL8_XL`).
  - Registers store the offsets directly: $Reg_i = \text{round}(\text{Offset}_i)$.
- If any offset exceeds $127 \text{ mg}$:
  - The weight is scaled to **$16 \text{ mg/LSB}$** (`IIS3DWB_LSb_16mg` in `CTRL8_XL`).
  - Registers store the scaled offsets: $Reg_i = \text{round}(\text{Offset}_i / 16.0)$.

### 4.3 Applying and Persisting Offsets
1. The values are written to registers `X_OFS_USR` (`0x73`), `Y_OFS_USR` (`0x74`), and `Z_OFS_USR` (`0x75`).
2. The user offset block is enabled by setting `usr_off_on_out` in `CTRL8_XL` to `1`.
3. The calculated offsets are saved to the NVS partition namespace `iis3dwb_cal` so they can be loaded automatically on subsequent boots.
