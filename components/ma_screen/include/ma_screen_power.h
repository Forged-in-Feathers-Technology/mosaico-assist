/*
 * ma_screen_power: the sleep stages of the panel (D-18, D-16, UI-SPEC "Sleep stages"), pure C, no
 * IDF header, no clock of its own, no allocation.
 *
 * ACTIVE -> DIM at dim_after, -> OFF at off_after, both counted from the later of the last
 * activity and the last presence-clear. 0 means never for each. An off_after at or before a
 * non-zero dim_after is invalid: it is treated as never and counted (ma_screen_power_invalid).
 * The stage only gets deeper by itself; wake events bring it back to ACTIVE.
 *
 * Camera dot (D-16): when the OFF moment comes with the camera stream open the stage is
 * DOT_ONLY (panel on at the dim level, only the dot lit) instead of OFF; the stream opening in
 * OFF gives DOT_ONLY and closing in DOT_ONLY gives OFF.
 *
 * hold(true) is the arbiter being busy (a turn, ring, announcement, question or agent screen):
 * the stage is ACTIVE for the whole hold and the count restarts at the release.
 *
 * The first touch in DIM, OFF or DOT_ONLY only wakes and is consumed (touch returns true). A
 * press wakes and is not consumed (it starts a turn). A wake event (presence, HA) in ACTIVE
 * changes nothing, so a person sitting still does not hold the screen awake.
 *
 * Call take_stage after every call (and tick at least once a second): it returns true when the
 * stage changed since the last take.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    MA_PWR_ACTIVE = 0,
    MA_PWR_DIM,
    MA_PWR_OFF,
    MA_PWR_DOT_ONLY,
} ma_pwr_stage_t;

typedef struct {
    uint32_t dim_after_ms; /* 0 = never */
    uint32_t off_after_ms; /* 0 = never */
} ma_pwr_cfg_t;

typedef struct {
    ma_pwr_cfg_t cfg;
    uint32_t invalid; /* off settings treated as never */
    ma_pwr_stage_t stage;
    bool changed;
    bool busy;
    bool camera;
    uint32_t ref_ms; /* the later of the last activity and the last presence-clear */
} ma_screen_power_t;

void ma_screen_power_init(ma_screen_power_t *p, ma_pwr_cfg_t cfg, uint32_t now_ms);
void ma_screen_power_set_cfg(ma_screen_power_t *p, ma_pwr_cfg_t cfg);
void ma_screen_power_activity(ma_screen_power_t *p, uint32_t now_ms);
void ma_screen_power_hold(ma_screen_power_t *p, bool busy, uint32_t now_ms);
void ma_screen_power_presence_clear(ma_screen_power_t *p, uint32_t now_ms);
void ma_screen_power_camera(ma_screen_power_t *p, bool stream_open, uint32_t now_ms);
bool ma_screen_power_touch(ma_screen_power_t *p, uint32_t now_ms); /* true = consumed */
void ma_screen_power_press(ma_screen_power_t *p, uint32_t now_ms);
void ma_screen_power_wake(ma_screen_power_t *p, uint32_t now_ms);
void ma_screen_power_tick(ma_screen_power_t *p, uint32_t now_ms);
bool ma_screen_power_take_stage(ma_screen_power_t *p, ma_pwr_stage_t *stage);
ma_pwr_stage_t ma_screen_power_stage(const ma_screen_power_t *p);
uint32_t ma_screen_power_invalid(const ma_screen_power_t *p);

#ifdef __cplusplus
}
#endif
