/*
 * Presence service (PRES-01 to PRES-04; D-13, D-14, D-16, D-19, D-20, D-24).
 *
 * Opens the left-slot camera while presence is wanted, runs face detection at a low rate and feeds ONE boolean
 * per pass into the pure core (ma_presence_core.h). The frame, any box and any score stay inside the presence
 * task. This component reads no Home Assistant config and names no ma_ha_ header or component (the privacy
 * source rule of check_no_camera_egress.py --source): main.c maps its settings to ma_presence_settings_t.
 */
#ifndef MA_PRESENCE_H
#define MA_PRESENCE_H

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"
#include "ma_presence_core.h"

#ifdef __cplusplus
extern "C" {
#endif

/* All callbacks run on the presence task: they must only post and return. */
typedef struct {
    void (*on_stream)(bool open, void *ctx);     /* the camera stream really opened / really stopped (the dot) */
    void (*on_publish)(bool occupied, void *ctx); /* OCCUPIED / CLEAR, once per transition */
    void (*on_wake)(void *ctx);                  /* a confirmed face after the wake gap: wake the screen, no sound */
    void (*on_clear)(void *ctx);                 /* the room cleared */
    void (*on_consent)(bool ask, void *ctx);     /* true: show the on-device prompt, false: take it down (D-13) */
    void *ctx;
} ma_presence_cbs_t;

typedef struct {
    ma_pres_mode_t mode;
    uint32_t clear_s;   /* seconds; 0 keeps the default */
    bool pause_set;     /* false: use CONFIG_MA_PRESENCE_PAUSE_DEFAULT_* */
    ma_pres_pause_t pause;
} ma_presence_settings_t;

/* Creates the core and the presence task. Mode OFF never opens the camera. ESP_ERR_INVALID_STATE when called
 * twice. The settings and callbacks are copied. */
esp_err_t ma_presence_start(const ma_presence_cbs_t *cbs, const ma_presence_settings_t *settings);

/* Copies and posts to the presence task; applies without a reboot. Safe from any task. */
void ma_presence_apply_settings(const ma_presence_settings_t *settings);

/* A voice turn started (true) or ended (false). Posts only. */
void ma_presence_set_turn(bool in_turn);

/* The Home Assistant control entity state; honoured only in mode HA by the core. Posts only. */
void ma_presence_set_remote(bool on);

/*
 * The on-device answer to the camera prompt: Allow (true) or Deny (false). For the tap path ONLY (D-19): the
 * stored grant is written from nothing but this call, so no code on the network side (web page, Home Assistant,
 * POST /api/ha) may ever call it. Posts and returns; ignored unless a prompt is pending and visible.
 */
void ma_presence_consent_answer(bool allow);

/* The owner reports the prompt visible (true) or hidden (false); the 30 s answer window runs while visible. Posts. */
void ma_presence_consent_shown(bool shown);

/* off, wait, clear, occupied, nocam, error, ask, denied (static string). */
const char *ma_presence_state_name(void);

#ifdef __cplusplus
}
#endif
#endif
