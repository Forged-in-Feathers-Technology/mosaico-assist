/*
 * ma_face: the product face. Opens an exclusive LVGL session on the display and
 * shows the idle eyes (UI-SPEC "Face States"). In CONFIG_MA_FACE_SKIP_VENDOR_UI
 * mode (D-07) it first starts a stub baseline producer, because
 * display_service_open() needs a presenter-backed baseline and the vendor UI
 * (which normally supplies one) is not started.
 *
 * The session is opened with no exit_request_cb, so the display_service
 * bottom-edge exit gesture cannot tear it down (UI-SPEC Integration Note 1).
 */
#pragma once

#include <stdbool.h>

#include "esp_err.h"
#include "ma_face_model.h"
#include "ma_screen_spec.h"

#ifdef __cplusplus
extern "C" {
#endif

/**
 * Bring up the face. Never aborts: every failure is logged and the first error is
 * returned. Call once, after the display rotation and brightness are cached and
 * (in D-08 mode) after mosaic_ui_start().
 */
esp_err_t ma_face_start(void);

/** True once ma_face_start() has opened its session and loaded the idle screen. */
bool ma_face_is_ready(void);

/**
 * Hand the face a view. Callable from any task: the view is merged under a mutex into the newest
 * view (older turn_id is dropped, ESP_ERR_INVALID_VERSION) and drawn on the LVGL task within one
 * 16 ms tick. The texts must be NUL terminated; both are sanitised to ASCII. ESP_ERR_INVALID_STATE
 * before ma_face_start() has built the screen.
 */
esp_err_t ma_face_set_view(const ma_face_view_t *v);

/**
 * Gestures reported by the face. The face renders views and reports gestures; it never starts
 * or cancels a turn itself. All three run on the LVGL task and MUST return fast: post to your
 * own queue and return. NULL members are skipped.
 *   on_cancel_tap  a tap outside a visible strip while a turn runs (listening, thinking, speaking), or
 *                  while a timer rings (the hub stops the ring, D-08), or while the stage is not ACTIVE
 *                  (the hub wakes the screen; the tap is consumed). A tap never starts a turn.
 *   on_mute        the mic toggle was pressed; `muted` is the new value (the icon already
 *                  follows; ma_face_set_muted() confirms or corrects it).
 *   on_volume      the slider: (pct, false) while dragging, (pct, true) once on release. pct is a
 *                  multiple of 5 in 0..100.
 *   on_consent     a tap on Allow (allow true) or Deny (allow false) of the camera consent prompt
 *                  (plan 05-08, D-13). Only a tap on one of the two buttons answers; the prompt is
 *                  already closed when this runs. Runs on the LVGL task: post only.
 */
typedef struct {
    void (*on_cancel_tap)(void *ctx);
    void (*on_mute)(bool muted, void *ctx);
    void (*on_volume)(int pct, bool final, void *ctx);
    void (*on_consent)(bool allow, void *ctx);
    void *ctx;
} ma_face_cbs_t;

/** Copies *cbs (any task). NULL clears the callbacks. */
void ma_face_set_callbacks(const ma_face_cbs_t *cbs);

/** Move the strip's slider, percent label and speaker glyph; never calls back (any task). */
void ma_face_set_volume(int pct);

/** Set the strip's mic toggle and the Mic on / Mic off text; never calls back (any task). */
void ma_face_set_muted(bool muted);

/* ---- plan 04-12: overlays, ring, camera dot, sleep stages, look-up ---- */

/**
 * Hand the face the timer snapshot (HA-04). Callable from any task: the snapshot is copied under the
 * face's mutex and drawn on the LVGL task within one tick. Tracked timers (`n`, soonest first) show
 * as the chip and the card and count down locally from the moment they arrive; `ringing` > 0 puts the
 * face into the ring view (state MA_FACE_RINGING). Send a new snapshot on every change from the hub,
 * not once a second. NULL is an empty snapshot.
 */
void ma_face_set_timers(const ma_face_timers_t *t);

/**
 * The camera indicator (PRES-03, D-16): true exactly while the camera stream is open, false when it is
 * truly stopped. Pass the stream state, never the presence setting. The dot lives on the display's top
 * layer, so no screen, card, ring view or sleep stage covers it. Callable from any task. Returns false when
 * the request could not be queued (face busy); the caller retries.
 */
bool ma_face_set_camera_dot(bool stream_open);

/** The sleep stages (D-18). The face only renders them; the schedule belongs to the caller. */
typedef enum {
    MA_FACE_STAGE_ACTIVE = 0, /* saved brightness */
    MA_FACE_STAGE_DIM,        /* 20% of the saved brightness, face keeps animating */
    MA_FACE_STAGE_OFF,        /* 0%, then the panel is switched off and the face animation is paused */
    MA_FACE_STAGE_DOT_ONLY,   /* panel on at the dim level, every face object hidden, only the dot lit */
} ma_face_stage_t;

/** Request a stage (any task; the newest request wins within a tick). The saved brightness is read from
 * the display service whenever the stage leaves ACTIVE; ACTIVE ramps back to it over 300 ms. */
void ma_face_set_stage(ma_face_stage_t s);

/** The stage the face has rendered so far (the last one applied on the LVGL task). */
ma_face_stage_t ma_face_stage(void);

/** The presence glance (D-13): both eyes up 16 px over 200 ms, hold 1,500 ms, back over 400 ms. Does
 * nothing unless the face is idle with eyes showing; no Homie, no sound, no caption. Any task. */
void ma_face_look_up(void);

/** Close the timer card now (any task). Call it when a higher-priority screen appears. */
void ma_face_close_card(void);

/** True while the timer card is open (any task). */
bool ma_face_card_open(void);

/* ---- plan 04-17: the agent screen (UI-04, UI-05, D-10, D-11, D-25) ---- */

/**
 * Show the agent screen `screen_seq` (any task). The spec is copied; the pointer is not kept. The LVGL
 * task builds a separate 480 x 480 screen on the face's display session within one tick; a screen that
 * shows already is replaced. Pass what the hub's arbiter validated: the renderer draws it as given.
 */
void ma_face_screen_show(uint32_t screen_seq, const ma_screen_spec_t *spec);

/** The time box of screen `screen_seq` starts now: the expiry bar runs for box_ms (any task). */
void ma_face_screen_box_start(uint32_t screen_seq, uint32_t box_ms);

/** Delete the agent screen `screen_seq` and load the face again, no fade (any task). Another seq is ignored. */
void ma_face_screen_hide(uint32_t screen_seq);

/** True from ma_face_screen_show until the matching hide (any task). A tap then reaches the hub. */
bool ma_face_screen_shown(void);

/* ---- plan 05-08: the camera consent prompt (D-13, D-14) ---- */

/**
 * Open (true) or close (false) the "Turn on the camera?" prompt (any task). It is drawn on the display's
 * top layer within one tick, below the camera dot and the timer chip, and adds nothing to the face
 * screen. While it is open only a tap on Allow or Deny answers (ma_face_cbs_t.on_consent); every other
 * tap and every swipe is consumed. Opening hides the strip and closes the timer card. A tap on a button
 * closes the prompt itself; closing it again here is harmless. When to show it (arbitration, the 30 s
 * window, the power stage) belongs to the caller.
 */
void ma_face_consent_set(bool open);

/** True while the prompt is drawn (any task). */
bool ma_face_consent_open(void);

#ifdef __cplusplus
}
#endif
