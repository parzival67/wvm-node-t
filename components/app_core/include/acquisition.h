#ifndef ACQUISITION_H
#define ACQUISITION_H

#include <stdbool.h>
#include <stdint.h>
#include "iis3dwb_reg.h"

typedef enum {
    ACQ_AXIS_X = 0,
    ACQ_AXIS_Y = 1,
    ACQ_AXIS_Z = 2
} acq_axis_t;

typedef struct {
    bool passed;
    float delta_x_mg;
    float delta_y_mg;
    float delta_z_mg;
    char detail[256];
} acq_self_test_result_t;

typedef struct {
    bool success;
    float offset_x_mg;
    float offset_y_mg;
    float offset_z_mg;
    char detail[256];
} acq_calibration_result_t;

void acquisition_init(void);
void acquisition_start_streaming(const char *target_ip, uint16_t target_port);
void acquisition_stop_streaming(void);
bool acquisition_is_streaming(void);
void acquisition_set_full_scale(uint8_t fs_g);
uint8_t acquisition_get_full_scale(void);
void acquisition_set_axis(acq_axis_t axis);
char acquisition_get_axis_char(void);
acq_self_test_result_t acquisition_perform_self_test(void);
acq_calibration_result_t acquisition_perform_calibration(void);
uint32_t acquisition_get_overrun_count(void);
uint64_t acquisition_get_last_activity_us(void);
uint16_t acquisition_get_active_port(void);
void acquisition_get_calibration_offsets(float *x_mg, float *y_mg, float *z_mg, bool *active);
void acquisition_get_debug_stats(uint32_t *tx_cnt, uint32_t *samples_cnt, uint16_t *q_len, uint16_t *last_level, int *last_errno, int32_t *status_ret);
void acquisition_get_reg_dump(uint8_t *ctrl1, uint8_t *fctrl3, uint8_t *fctrl4, uint8_t *stat, uint16_t *fstat);

#endif // ACQUISITION_H

