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

#ifdef __cplusplus
}
#endif
