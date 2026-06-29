#include <string.h>
#include "driver/spi_master.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "iis3dwb_reg.h"
#include "iis3dwb_port.h"

extern spi_device_handle_t iis3dwb_spi;

static SemaphoreHandle_t spi_mutex = NULL;

void platform_spi_init(void)
{
    if (spi_mutex == NULL) {
        spi_mutex = xSemaphoreCreateMutex();
    }
}

// Pre-allocated DMA buffers for high-speed reads
#define SPI_BUFFER_SIZE 4096
static uint8_t spi_tx_buf[SPI_BUFFER_SIZE];
static uint8_t spi_rx_buf[SPI_BUFFER_SIZE];

// ------------------------------
// WRITE REGISTER
// ------------------------------
int32_t platform_write(void *handle, uint8_t reg,
                       const uint8_t *bufp, uint16_t len)
{
    if (len > SPI_BUFFER_SIZE - 1) return -1;

    if (spi_mutex == NULL) {
        spi_mutex = xSemaphoreCreateMutex();
    }
    if (spi_mutex != NULL) {
        if (xSemaphoreTake(spi_mutex, portMAX_DELAY) != pdTRUE) {
            return -1;
        }
    }

    uint8_t *tx = spi_tx_buf;
    tx[0] = reg & 0x7F;  // Write command
    memcpy(&tx[1], bufp, len);

    spi_transaction_t t = {
        .length = (len + 1) * 8,
        .tx_buffer = tx,
        .rx_buffer = NULL
    };

    esp_err_t ret = spi_device_transmit(iis3dwb_spi, &t);

    if (spi_mutex != NULL) {
        xSemaphoreGive(spi_mutex);
    }
    return (ret == ESP_OK) ? 0 : -1;
}

// ------------------------------
// READ REGISTER / FIFO (Optimized)
// ------------------------------
int32_t platform_read(void *handle, uint8_t reg,
                      uint8_t *bufp, uint16_t len)
{
    if (len > SPI_BUFFER_SIZE - 1) return -1;

    if (spi_mutex == NULL) {
        spi_mutex = xSemaphoreCreateMutex();
    }
    if (spi_mutex != NULL) {
        if (xSemaphoreTake(spi_mutex, portMAX_DELAY) != pdTRUE) {
            return -1;
        }
    }

    uint8_t *tx = spi_tx_buf;
    uint8_t *rx = spi_rx_buf;

    tx[0] = reg | 0x80;  // Read command
    memset(&tx[1], 0x00, len);

    spi_transaction_t t = {
        .length = (len + 1) * 8,
        .tx_buffer = tx,
        .rx_buffer = rx
    };

    esp_err_t ret = spi_device_transmit(iis3dwb_spi, &t);
    if (ret != ESP_OK) {
        if (spi_mutex != NULL) {
            xSemaphoreGive(spi_mutex);
        }
        return -1;
    }

    memcpy(bufp, &rx[1], len);

    if (spi_mutex != NULL) {
        xSemaphoreGive(spi_mutex);
    }
    return 0;
}
