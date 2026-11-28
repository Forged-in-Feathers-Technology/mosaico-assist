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
 *   on_cancel_tap  a tap outside a visible strip while a turn runs (listening, thinking, speaking).
 *                  A tap never starts a turn.
 *   on_mute        the mic toggle was pressed; `muted` is the new value (the icon already
 *                  follows; ma_face_set_muted() confirms or corrects it).
 *   on_volume      the slider: (pct, false) while dragging, (pct, true) once on release. pct is a
 *                  multiple of 5 in 0..100.
 */
typedef struct {
    void (*on_cancel_tap)(void *ctx);
    void (*on_mute)(bool muted, void *ctx);
    void (*on_volume)(int pct, bool final, void *ctx);
    void *ctx;
} ma_face_cbs_t;

/** Copies *cbs (any task). NULL clears the callbacks. */
void ma_face_set_callbacks(const ma_face_cbs_t *cbs);

/** Move the strip's slider, percent label and speaker glyph; never calls back (any task). */
void ma_face_set_volume(int pct);

/** Set the strip's mic toggle and the Mic on / Mic off text; never calls back (any task). */
void ma_face_set_muted(bool muted);

#ifdef __cplusplus
}
#endif
