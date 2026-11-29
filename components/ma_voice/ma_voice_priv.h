/*
 * ma_voice internal seams between the service task, the audio path, the HA sink and the face glue.
 * Not a public header: nothing outside components/ma_voice includes it.
 *
 * ma_ha_link_core.h and ma_face_model.h both define MA_LINK_* enumerators, so no file may include
 * both. The glue (face side) and the service (link side) talk through ma_voice_glue_link_t.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"
#include "ma_tone.h"
#include "ma_voice_core.h"
#include "ma_voice_sink.h"

#ifdef __cplusplus
extern "C" {
#endif

#define MA_VOICE_FRAME_SAMPLES 320   /* 20 ms at 16 kHz mono */
#define MA_VOICE_FRAME_BYTES   (MA_VOICE_FRAME_SAMPLES * 2)
#define MA_VOICE_RATE          16000

/* ---- audio (ma_voice_audio.c) ---- */

typedef enum { MA_VPLAY_STARTED = 0, MA_VPLAY_FINISHED, MA_VPLAY_FAILED } ma_vplay_evt_t;

/* Open the mixer track and create the player, once. player_cb runs on the player task: post and return. */
esp_err_t ma_voice_audio_start(void (*player_cb)(ma_vplay_evt_t evt));
/* Flush the track, render the tone at the track rate and queue it. Returns its length in ms, or -1. */
int32_t ma_voice_audio_play_tone(ma_tone_id_t id);
bool ma_voice_audio_track_drained(void);
void ma_voice_audio_flush(void);
esp_err_t ma_voice_audio_play_url(const char *url);
/* Stop the player and flush the track. */
void ma_voice_audio_stop_player(void);
/* Capture subscriber: opened per turn only. ESP_ERR_INVALID_STATE means the role is taken. */
esp_err_t ma_voice_capture_open(void);
void ma_voice_capture_close(void);
/* One complete 20 ms frame, or NULL when less than a frame has arrived. Never blocks. */
const int16_t *ma_voice_capture_read_frame(void);

/* ---- HA sink (ma_voice_sink_ha.c) ---- */

esp_err_t ma_voice_sink_ha_init(void);
const ma_voice_sink_t *ma_voice_sink_ha(void);
/* The stt_binary_handler_id of this turn's run, from the run-start event (any time in the turn). */
void ma_voice_sink_ha_set_handler(uint32_t turn_id, uint8_t handler);
uint32_t ma_voice_sink_ha_dropped(void);

/* ---- face glue (ma_voice_glue.c) ---- */

typedef enum {
    MA_GLUE_LINK_UNCONFIGURED = 0,
    MA_GLUE_LINK_WIFI_DOWN,
    MA_GLUE_LINK_HA_DOWN,
    MA_GLUE_LINK_AUTH_FAILED,
    MA_GLUE_LINK_UP,
} ma_voice_glue_link_t;

/* Register the face callbacks; they post to the service queue through the ma_voice_post_* calls. */
esp_err_t ma_voice_glue_init(void);
void ma_voice_glue_apply_view(const ma_voice_view_t *v, uint32_t turn_id);
void ma_voice_glue_set_link(ma_voice_glue_link_t link, uint32_t turn_id);
void ma_voice_glue_set_volume(int pct);
void ma_voice_glue_set_muted(bool muted);

/* ---- posts into the service queue (ma_voice_service.c); any task, never blocks ---- */

void ma_voice_post_tap(void);
void ma_voice_post_mute(bool muted);
void ma_voice_post_volume(int pct, bool final);

#ifdef __cplusplus
}
#endif
