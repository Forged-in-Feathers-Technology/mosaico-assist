/*
 * ma_voice: the device shell of the push-to-talk voice loop (plan 02-10).
 *
 * ma_voice_service_start() binds the AI button, creates the one service task that owns the pure
 * turn core (ma_voice_core.h), the Home Assistant link (ma_ha_link) and the audio path (one mixer
 * track, one player, one capture subscriber per turn), and connects the face (ma_face).
 */
#pragma once

#include "app_settings_service.h"
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

/**
 * Start the voice loop once. Call after app_settings_service_restore_audio() and after
 * wifi_manager_init() and ma_face_start(). Returns ESP_ERR_INVALID_STATE when already started,
 * ESP_ERR_NO_MEM when the task, a queue or a buffer cannot be allocated. The AI button, the
 * audio path and the face callbacks are best effort: a failure there is logged and the service
 * still starts (the first such error is returned after the start has finished).
 */
esp_err_t ma_voice_service_start(app_settings_service_handle_t settings);

#ifdef __cplusplus
}
#endif
