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
#include "ma_timer_core.h"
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
/* Announcement feeder (plan 04-14): read the announcement from the registered source, convert it to the
 * track rate and write the one track. done(id, ok) runs on the feeder task once the track has drained
 * (ok) or the feed failed (not ok); it is never called after ma_voice_audio_stop_source. Register the
 * source once, before the first play_source. play_source returns ESP_ERR_INVALID_STATE when a feed is
 * still running or no source is registered. */
void ma_voice_audio_source_init(size_t (*read)(uint32_t id, int16_t *out, size_t samples),
                                void (*done)(uint32_t id, bool ok));
esp_err_t ma_voice_audio_play_source(uint32_t id, uint32_t rate, uint32_t samples);
void ma_voice_audio_stop_source(void);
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
/* Plan 04-14: the announcement face (speaking eyes, label "Announcement") on or off, and the timer view. */
void ma_voice_glue_announce(bool active, uint32_t turn_id);
void ma_voice_glue_set_timers(const ma_timer_view_t *v);
void ma_voice_glue_set_volume(int pct);
void ma_voice_glue_set_muted(bool muted);

/* ---- the hub (ma_voice_sat.c): timer core, arbiter and sleep stages; the service task only ---- */

typedef struct {
    void (*start_turn)(uint32_t now_ms);          /* the arbiter said START_TURN: the Phase 3 press */
    void (*pass)(bool press, uint32_t now_ms);    /* PASS_TO_VOICE: the Phase 3 press or tap handling */
    /* Plan 04-15 (D-21): the arbiter started a question item. ask runs ma_voice_core_ha_ask and drains the
     * core; true = the turn runs (the voice edge hands the arbiter over). answer_empty writes an empty
     * answer to HA's helper (the core refused, or the item never got to start, D-04). */
    bool (*ask)(const char *prompt, uint32_t now_ms);
    void (*answer_empty)(uint32_t now_ms);
} ma_voice_sat_ops_t;

void ma_voice_sat_init(const ma_voice_sat_ops_t *ops, uint32_t now_ms);
void ma_voice_sat_tick(uint32_t now_ms);
void ma_voice_sat_timer_event(const ma_timer_evt_t *e, uint32_t now_ms);
void ma_voice_sat_announce_ready(uint32_t id, uint32_t rate, uint32_t samples, uint32_t now_ms);
void ma_voice_sat_release_unposted(uint32_t id);   /* any task: the post failed, release the pool slot */
void ma_voice_sat_announce_cancel(uint32_t id, uint32_t now_ms);
void ma_voice_sat_feed_result(uint32_t id, bool ok, uint32_t now_ms);
/* Every AI-button press (press true) and face tap goes through here: power stage first, then the arbiter. */
void ma_voice_sat_input(bool press, uint32_t now_ms);
void ma_voice_sat_turn_edge(bool in_turn, uint32_t turn_id, uint32_t now_ms);
void ma_voice_sat_turn_playback(bool started, uint32_t turn_id, uint32_t now_ms);
void ma_voice_sat_cfg_changed(uint32_t now_ms);
/* Plan 04-15: a prompt arrived in HA's question helper (service task). At most two wait; a third replaces
 * the oldest waiting one, which is answered empty. The prompt is copied and wiped when its item ends. */
void ma_voice_sat_question(const char *prompt, uint32_t now_ms);
/* Plan 04-17: the agent's screen request was copied into the hub's request slot; run it (service task). */
void ma_voice_sat_screen_request(uint32_t now_ms);
/* Plan 05-09 (D-13): presence asks for, or withdraws, the camera prompt; the face reported a tap on Allow or Deny. */
void ma_voice_sat_consent_ask(bool ask, uint32_t now_ms);
void ma_voice_sat_consent_answer(bool allow, uint32_t now_ms);
typedef enum { MA_SAT_PRES_WAKE = 0, MA_SAT_PRES_CLEAR, MA_SAT_PRES_CAMERA } ma_voice_sat_pres_t;
void ma_voice_sat_presence(ma_voice_sat_pres_t kind, bool open, uint32_t now_ms);

/* ---- posts into the service queue (ma_voice_service.c); any task, never blocks ---- */

void ma_voice_post_tap(void);
/* Plan 05-09: the face's on_consent (LVGL task): a tap on Allow (true) or Deny (false). */
void ma_voice_post_consent_answer(bool allow);
/* Plan 04-17: wake the service task for the pending screen request. False when the queue is full. */
bool ma_voice_post_screen_request(void);
/* The announcement feeder's report (feeder task): ok = played to the end, not ok = the feed failed. */
void ma_voice_post_feed_result(uint32_t id, bool ok);
void ma_voice_post_mute(bool muted);
void ma_voice_post_volume(int pct, bool final);

#ifdef __cplusplus
}
#endif
