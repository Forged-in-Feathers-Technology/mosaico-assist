/*
 * ma_voice: the device shell of the push-to-talk voice loop (plan 02-10).
 *
 * ma_voice_service_start() binds the AI button, creates the one service task that owns the pure
 * turn core (ma_voice_core.h), the Home Assistant link (ma_ha_link) and the audio path (one mixer
 * track, one player, one capture subscriber per turn), and connects the face (ma_face).
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "app_settings_service.h"
#include "esp_err.h"
#include "ma_screen_arbiter.h"
#include "ma_screen_spec.h"
#include "ma_timer_core.h"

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

/* ---- the hub (plan 04-14): thread-safe posts into the voice service task ----
 *
 * The timer core, the screen arbiter and the sleep stages all run on the service task; every other
 * task only copies an event into its queue with these calls. None of them blocks (a full queue drops
 * the event and counts it). */

/** A Wyoming timer event (HA-04), already converted to the timer core's type. */
void ma_voice_post_timer_event(const ma_timer_evt_t *e);

/** An announcement of `samples` samples at `rate` Hz is held in the Wyoming pool (HA-05). */
void ma_voice_post_announce_ready(uint32_t id, uint32_t rate, uint32_t samples);
/** A READY announcement that never started is gone; its pool slot is already released. */
void ma_voice_post_announce_cancel(uint32_t id);

/** Where the hub reads an announcement's samples and tells the pool it is over. `read` returns the
 * samples copied (0 at the end or for an unknown id); `finished(id, played)` releases the slot and,
 * when played is true, lets HA know. Registered once, before the first announcement. */
typedef struct {
    size_t (*read)(uint32_t id, int16_t *out, size_t samples);
    void (*finished)(uint32_t id, bool played);
} ma_voice_announce_src_t;
void ma_voice_set_announce_source(const ma_voice_announce_src_t *src);

/** Presence (D-13, D-18): a person arrived (wakes a sleeping screen, glance up), the room cleared
 * (restarts the sleep count), the camera stream opened or closed (the dot, the Dot-only stage). */
void ma_voice_post_presence_wake(void);
void ma_voice_post_presence_clear(void);
void ma_voice_post_camera_stream(bool open);

/** Camera consent (D-13, D-14). The presence task asks (true) or withdraws (false) the on-device prompt; the
 * hub opens it only when it can be answered (never over audio) and reports back through the consent hook:
 * `shown(true/false)` when the prompt becomes visible or hidden (the 30 s window runs while visible) and
 * `answer(allow)` for a deliberate tap on Allow or Deny, or for an AI-button press (which is Deny). The hook is
 * registered once in main.c; both calls run on the service task and must return at once. */
void ma_voice_post_consent_ask(bool ask);
typedef struct {
    void (*answer)(bool allow);
    void (*shown)(bool shown);
} ma_voice_consent_hook_t;
void ma_voice_set_consent_hook(const ma_voice_consent_hook_t *hook);

/** Called on the service task at every voice-turn edge (PRES-04): presence pauses while in_turn.
 * Runs inside the hub: it must return at once. NULL clears. */
void ma_voice_set_turn_hook(void (*fn)(bool in_turn, void *ctx), void *ctx);

/** Where the hub sends the agent screen actions of the arbiter (UI-04, plan 04-17 registers it; NULL
 * until then and the actions are dropped). Called on the service task. `spec` is the hub's screen
 * slot, valid only for the duration of the call; the sink copies what it keeps. */
typedef struct {
    void (*show)(uint32_t screen_seq, const ma_screen_spec_t *spec, uint32_t box_ms, void *ctx);
    void (*hide)(uint32_t screen_seq, int reason, void *ctx);
    void (*box_start)(uint32_t screen_seq, uint32_t box_ms, void *ctx);
    void *ctx;
} ma_voice_screen_sink_t;
void ma_voice_set_screen_sink(const ma_voice_screen_sink_t *sink);

/** The agent's screen request (plan 04-17, UI-04): called from the ESP-Claw core task through
 * ma_agent_set_screen_handler. The spec is copied; the call blocks until the hub's arbiter answers or
 * timeout_ms passes (then BUSY, and the hub drops the request if it arrives late). owner_turn is the
 * voice turn that asked (0 for web chat). SHOWN: the screen is up; HELD: it shows when the owning
 * turn's answer starts playing; BUSY: something more important owns the screen, nothing is drawn. */
ma_arb_verdict_t ma_voice_screen_request(const ma_screen_spec_t *spec, uint32_t owner_turn, uint32_t timeout_ms);

#ifdef __cplusplus
}
#endif
