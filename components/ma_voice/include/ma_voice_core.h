/*
 * ma_voice_core: the push-to-talk turn state machine, pure C, no IDF header, no clock of its own.
 *
 * One turn (Design B): press -> listen tone and run request -> capture opens after the tone plus a
 * guard -> frames to the sink -> end of audio (HA's stt-vad-end, the 20 s cap or the Quick gate)
 * -> end tone -> transcript -> conversation -> TTS run -> reply URL -> playback -> idle.
 *
 * The caller owns the clock: every input carries now_ms (a free-running uint32 millisecond count;
 * wrap-safe) and calls ma_voice_core_tick often (<= 20 ms apart). The core never blocks, never
 * allocates and never does I/O. It answers with actions: after EVERY core call, drain the queue
 * with ma_voice_core_take_actions and execute the actions in order. Text and url pointers inside
 * actions point into core-owned buffers and stay valid only until the next core call, so drain
 * before calling again.
 *
 * Two things start a turn (the turn origin): the AI button press, and a Home Assistant question
 * (a question from the HA helper bridge, D-21). A question speaks its prompt with HA's TTS, then listens exactly as
 * after a press (D-03) and returns the transcript, or an empty answer (D-04), through exactly one
 * SEND_ANSWER; the transcript of a question is never routed to a brain.
 *
 * Privacy (VOX-02, D-21 leg b, D-03): OPEN_CAPTURE is emitted only inside a turn that a press or a
 * question started, a question only after its prompt finished playing and never while muted, so
 * with neither the capture subscriber is never opened. counters.subscriber_opens counts
 * OPEN_CAPTURE actions and is reported by the MAPRIV line.
 *
 * Events carry the turn_id the request was sent under. An event whose turn_id is not the current
 * turn, or that arrives while idle, is dropped and counted (stale_events_dropped).
 *
 * SEND_UNSUBSCRIBE carries run_id 0 when the run was requested but its run-start has not arrived
 * yet; the link layer then resolves the run from the action's turn_id.
 *
 * The caller must deliver ma_voice_core_tone_done(LISTEN) for every listen tone it started, also
 * when the tone failed to play: the core waits for it before it opens capture.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "ma_reply.h"   /* ma_reply_carry_t */
#include "ma_router.h"  /* ma_router_cfg_t */
#include "ma_tone.h"    /* ma_tone_id_t */

#ifdef __cplusplus
extern "C" {
#endif


#define MA_VOICE_TEXT_MAX 1024  /* request and response text, with the NUL (same cap as ma_ha_proto) */
#define MA_VOICE_URL_MAX  2049  /* reply URL, with the NUL */
#define MA_VOICE_ACTIONS_MAX 16 /* queue depth; one call emits at most 8 */
#define MA_VOICE_PROMPT_MAX  256 /* a question prompt, with the NUL (cut on a UTF-8 boundary to 255 bytes) */

typedef enum {
    MA_EOS_DEFAULT = 0,  /* HA's VAD ends the audio (stt-vad-end) */
    MA_EOS_QUICK = 1,    /* a small on-device energy gate also ends it (PR-01) */
} ma_eos_mode_t;

typedef struct {
    uint32_t listen_cap_ms;        /* capture open -> end of audio, 20000 */
    uint32_t reply_timeout_ms;     /* end of audio -> reply URL (and PLAY_URL -> first audio), 20000 */
    uint32_t run_start_timeout_ms; /* press -> run-start from HA, 5000 */
    uint32_t capture_guard_ms;     /* listen tone done -> capture opens, 40 */
    uint32_t frame_ms;             /* duration of each frame passed to ma_voice_core_frame, 20 */
    ma_eos_mode_t eos_mode;
    uint32_t quick_rms_threshold;  /* RMS strictly above this is speech (s16 units) */
    uint32_t quick_speech_frames;  /* consecutive speech frames before the gate arms, 3 */
    uint32_t quick_hangover_ms;    /* silence after speech that ends the turn, 400 */
    uint32_t fallback_timeout_ms;  /* handoff -> the fallback brain's reply, 15000 (D-04) */
    uint32_t reply_cap_bytes;      /* a fallback brain's reply is cut to this before TTS, 300 (D-06) */
    uint32_t followup_window_ms;   /* after a brain turn the next one carries it, 180000 (D-07) */
} ma_voice_core_cfg_t;

typedef enum {
    MA_VOICE_IDLE = 0,
    MA_VOICE_TONE_IN,    /* listen tone playing, then the guard (view shows LISTENING) */
    MA_VOICE_LISTENING,  /* capture open */
    MA_VOICE_ENDING,     /* end of audio sent, transcript not yet here (view shows THINKING) */
    MA_VOICE_THINKING,   /* transcript, conversation, TTS run (view shows THINKING) */
    MA_VOICE_SPEAKING,   /* PLAY_URL emitted until playback is done (view shows SPEAKING only once audio starts) */
} ma_voice_turn_state_t;

typedef enum {
    MA_VOICE_ERR_NONE = 0,
    MA_VOICE_ERR_NOTHING_HEARD,
    MA_VOICE_ERR_HA_UNREACHABLE,
    MA_VOICE_ERR_TOO_LONG,
    MA_VOICE_ERR_PIPELINE_ERROR,
    MA_VOICE_ERR_REPLY_AUDIO_FAILED,
    MA_VOICE_ERR_BUSY,
    MA_VOICE_ERR_NO_BRAIN,             /* a miss and no fallback brain is configured or available */
    MA_VOICE_ERR_AGENT_NO_KEY,         /* brain ESP-Claw, but it has no key */
    MA_VOICE_ERR_AGENT_KEY_REJECTED,
    MA_VOICE_ERR_AGENT_UNREACHABLE,
    MA_VOICE_ERR_AGENT_TIMEOUT,        /* the brain stage ran past fallback_timeout_ms */
    MA_VOICE_ERR_HA_AI_FAILED,
} ma_voice_error_t;

/* Who answered the turn (D-08). One badge per route: SPEAK_HA is HA, HANDOFF_HA_AI is HA_AI,
 * HANDOFF_CLAW is AGENT, FAIL and "not yet known" are NONE. */
typedef enum {
    MA_VOICE_ANSWER_NONE = 0,
    MA_VOICE_ANSWER_HA,
    MA_VOICE_ANSWER_HA_AI,
    MA_VOICE_ANSWER_AGENT,
} ma_voice_answerer_t;

typedef enum {
    MA_VOICE_TOOL_READ = 0,
    MA_VOICE_TOOL_CONTROL,
    MA_VOICE_TOOL_BLOCKED,
    MA_VOICE_TOOL_FAILED,
} ma_voice_tool_kind_t;

/* One tool call of the agent, for the face. Names are the capability or tool id, outcome a short code. */
typedef struct {
    ma_voice_tool_kind_t kind;
    char name[48];
    char outcome[24];
} ma_voice_tool_t;

/* What started the turn. */
typedef enum {
    MA_VOICE_ORIGIN_PRESS = 0,
    MA_VOICE_ORIGIN_HA_QUESTION = 1,
} ma_voice_origin_t;

/* A prompt in the view: NONE, or the question of a Home Assistant question turn. */
typedef enum {
    MA_VOICE_PROMPT_NONE = 0,
    MA_VOICE_PROMPT_QUESTION = 1,
} ma_voice_prompt_t;

/* What the face shows. turn_state is IDLE, LISTENING, THINKING or SPEAKING only (TONE_IN is shown
 * as LISTENING, ENDING as THINKING). request_text and response_text are never NULL. */
typedef struct {
    ma_voice_turn_state_t turn_state;
    bool muted;
    bool link_up;
    ma_voice_error_t error;
    const char *request_text;
    const char *response_text;
    bool blink_mic_icon;  /* a press arrived while muted: blink the mic icon once */
    bool clear_caption;   /* drop both caption lines now */
    ma_voice_answerer_t answerer;  /* who answers this turn (NONE until the route is decided) */
    bool handoff;                  /* the turn went to a fallback brain */
    uint8_t tool_count;            /* tool calls seen this turn, saturating at 255 */
    ma_voice_tool_t tool_first;    /* the first call; valid when tool_count > 0 */
    ma_voice_tool_t tool_last;     /* the latest call shown; frozen once the reply text is there */
    ma_voice_origin_t origin;      /* what started this turn; the idle view that ends it carries it too */
    ma_voice_prompt_t prompt_kind; /* QUESTION from ask until the transcript arrives or the turn ends */
    const char *prompt_text;       /* never NULL; "" when prompt_kind is NONE */
} ma_voice_view_t;

typedef enum {
    MA_VOICE_ACT_PLAY_TONE = 0,
    MA_VOICE_ACT_OPEN_CAPTURE,
    MA_VOICE_ACT_CLOSE_CAPTURE,
    MA_VOICE_ACT_SEND_RUN_STT,
    MA_VOICE_ACT_SEND_END_OF_AUDIO,
    MA_VOICE_ACT_SEND_CONVERSATION,
    MA_VOICE_ACT_SEND_RUN_TTS,
    MA_VOICE_ACT_SEND_UNSUBSCRIBE,
    MA_VOICE_ACT_PLAY_URL,
    MA_VOICE_ACT_STOP_PLAYBACK,  /* stop the player and flush the mixer track */
    MA_VOICE_ACT_VIEW,
    MA_VOICE_ACT_HANDOFF_AGENT,  /* text: give this request to the ESP-Claw agent */
    MA_VOICE_ACT_CANCEL_AGENT,   /* abandon the in-flight ESP-Claw request */
    MA_VOICE_ACT_SEND_ANSWER,    /* text (may be empty): the answer of a question turn, once per question turn */
} ma_voice_action_kind_t;

typedef struct {
    ma_voice_action_kind_t kind;
    uint32_t turn_id;
    ma_tone_id_t tone;      /* PLAY_TONE */
    uint32_t run_id;        /* SEND_UNSUBSCRIBE (0: run-start not seen yet) */
    const char *text;       /* SEND_CONVERSATION, SEND_RUN_TTS, HANDOFF_AGENT, SEND_ANSWER */
    const char *agent_id;   /* SEND_CONVERSATION: step 1 is MA_ROUTER_BUILTIN_AGENT, a handoff names its agent */
    const char *conversation_id;  /* SEND_CONVERSATION: "" for none (never NULL) */
    const char *url;        /* PLAY_URL */
    ma_voice_view_t view;   /* VIEW */
} ma_voice_action_t;

typedef enum {
    MA_VOICE_EVT_RUN_STARTED = 0,  /* run_id, handler_id */
    MA_VOICE_EVT_VAD_END,
    MA_VOICE_EVT_STT_TEXT,         /* text */
    MA_VOICE_EVT_RUN_END,
    MA_VOICE_EVT_RUN_ERROR,        /* code */
    MA_VOICE_EVT_CONV_RESULT,      /* speech, response_type, code */
    MA_VOICE_EVT_TTS_URL,          /* url */
    MA_VOICE_EVT_PLAYBACK_STARTED,
    MA_VOICE_EVT_PLAYBACK_DONE,
    MA_VOICE_EVT_PLAYBACK_FAILED,
    MA_VOICE_EVT_BUSY,             /* the capture hub refused the subscriber */
    MA_VOICE_EVT_AGENT_REPLY,      /* text: the ESP-Claw agent's final answer */
    MA_VOICE_EVT_AGENT_TOOL,       /* tool: one tool call of the agent */
    MA_VOICE_EVT_AGENT_ERROR,      /* error: KEY_REJECTED, UNREACHABLE or NO_KEY (anything else is UNREACHABLE) */
} ma_voice_evt_kind_t;

typedef struct {
    uint32_t turn_id;
    ma_voice_evt_kind_t kind;
    uint32_t run_id;
    uint32_t handler_id;
    const char *text;
    const char *speech;
    const char *response_type;
    const char *code;
    const char *url;
    const char *conversation_id;      /* CONV_RESULT: HA's conversation id, may be NULL */
    const ma_voice_tool_t *tool;      /* AGENT_TOOL */
    ma_voice_error_t error;           /* AGENT_ERROR */
} ma_voice_evt_t;

typedef struct {
    uint32_t presses;
    uint32_t turns_started;
    uint32_t subscriber_opens;
    uint32_t frames_forwarded;
    uint32_t stale_events_dropped;
    uint32_t cancels;
} ma_voice_counters_t;

typedef enum {
    MA_VOICE_OUTCOME_OK = 0,
    MA_VOICE_OUTCOME_CANCEL,
    MA_VOICE_OUTCOME_ERR_NOTHING_HEARD,
    MA_VOICE_OUTCOME_ERR_HA_UNREACHABLE,
    MA_VOICE_OUTCOME_ERR_TOO_LONG,
    MA_VOICE_OUTCOME_ERR_PIPELINE_ERROR,
    MA_VOICE_OUTCOME_ERR_REPLY_AUDIO_FAILED,
    MA_VOICE_OUTCOME_ERR_BUSY,
    MA_VOICE_OUTCOME_ERR_NO_BRAIN,
    MA_VOICE_OUTCOME_ERR_AGENT_NO_KEY,
    MA_VOICE_OUTCOME_ERR_AGENT_KEY_REJECTED,
    MA_VOICE_OUTCOME_ERR_AGENT_UNREACHABLE,
    MA_VOICE_OUTCOME_ERR_AGENT_TIMEOUT,
    MA_VOICE_OUTCOME_ERR_HA_AI_FAILED,
} ma_voice_outcome_t;

/* One finished turn. Each stage is in ms after the press, or -1 when the turn never got there. */
typedef struct {
    uint32_t turn;
    ma_voice_outcome_t outcome;
    int32_t capture_open_ms;
    int32_t eos_ms;
    int32_t stt_end_ms;
    int32_t conv_end_ms;
    int32_t tts_url_ms;
    int32_t first_audio_ms;
    int32_t idle_ms;
    int brain;            /* 0 none, 1 ha_ai, 2 agent: which fallback brain the turn used */
    int32_t brain_end_ms; /* ms after the press when the brain's reply arrived, -1 when it never did */
} ma_voice_malat_t;

typedef struct ma_voice_core {
    /* private: treat as opaque, read through the accessors below */
    ma_voice_core_cfg_t cfg;
    ma_voice_turn_state_t state;
    uint32_t turn_id;
    bool muted;
    bool pending_mute;
    bool link_up;
    ma_voice_error_t error;
    uint32_t press_ms;      /* the turn's start: press or ask; MALAT stages count from here */
    uint32_t stt_start_ms;  /* the STT run's request: the run-start timeout counts from here */
    bool tone_done_seen;
    uint32_t open_at_ms;
    bool capture_open;
    uint32_t capture_open_abs_ms;
    bool reply_timer;
    uint32_t reply_deadline_ms;
    bool play_timer;
    uint32_t play_deadline_ms;
    int stage;  /* 0 stt, 1 conversation, 2 tts */
    bool run_active;
    bool run_started;
    bool run_unsub;
    uint32_t run_id;
    uint32_t handler_id;
    bool have_text;
    uint32_t gate_speech_run;
    uint32_t gate_silence_ms;
    bool gate_armed;
    char request_text[MA_VOICE_TEXT_MAX];
    char response_text[MA_VOICE_TEXT_MAX];
    char url[MA_VOICE_URL_MAX];
    ma_voice_malat_t malat;
    bool malat_ready;
    ma_voice_counters_t counters;
    /* Phase 3 brain stage */
    ma_router_cfg_t brain;  /* the running turn's snapshot; its strings point at brain_ha / brain_auto / brain_first */
    char brain_ha[64];
    char brain_auto[64];
    char brain_first[64];
    ma_brain_t next_brain;  /* set by ma_voice_core_set_brain, applied at the next press */
    bool next_claw_ready;
    char next_ha[64];
    char next_auto[64];
    char next_first[64];
    ma_voice_answerer_t answerer;
    bool handoff;
    int brain_kind;         /* 0 none, 1 ha_ai, 2 agent */
    char brain_agent_id[64];  /* the HA agent the running brain turn addressed, "" for ESP-Claw (WR-04) */
    bool brain_timer;
    uint32_t brain_deadline_ms;
    bool agent_inflight;    /* an ESP-Claw request is out and not yet answered or cancelled */
    bool reply_seen;        /* the brain's reply text is here: the tool records are frozen */
    uint8_t tool_count;
    ma_voice_tool_t tool_first;
    ma_voice_tool_t tool_last;
    char agent_text[MA_VOICE_TEXT_MAX];  /* the HANDOFF_AGENT text */
    ma_reply_carry_t carry;  /* D-07: the last brain turn, RAM only, dropped after followup_window_ms */
    /* HA question turn (D-21) */
    ma_voice_origin_t origin;
    bool q_prompting;       /* the prompt is being spoken: its PLAYBACK_DONE opens the listening */
    bool prompt_active;
    bool answer_sent;
    char prompt_text[MA_VOICE_PROMPT_MAX];
    char answer_text[MA_VOICE_TEXT_MAX];  /* the transcript for SEND_ANSWER; "" on every other path */
    ma_voice_action_t queue[MA_VOICE_ACTIONS_MAX];
    size_t queue_len;
    uint32_t actions_lost;
} ma_voice_core_t;

/** Fill `cfg` with the defaults (20000, 20000, 5000, 40, 20, MA_EOS_DEFAULT, 400, 3, 400, 15000, 300, 180000). */
void ma_voice_core_cfg_default(ma_voice_core_cfg_t *cfg);

/** Reset the core to idle, unmuted, link down. `cfg` NULL means defaults. Zero frame_ms becomes 20. */
void ma_voice_core_init(ma_voice_core_t *c, const ma_voice_core_cfg_t *cfg);

/* Inputs. All take now_ms. */
void ma_voice_core_press(ma_voice_core_t *c, uint32_t now_ms);  /* AI button: starts a press turn */
/** A Home Assistant question (D-21): speak `prompt` with HA's TTS, then listen as after a press and
 *  answer with exactly one SEND_ANSWER. Returns false, emits nothing and starts nothing when a turn
 *  runs, the prompt is NULL or blank, or the link is down. The prompt is copied and cut on a UTF-8
 *  boundary to 255 bytes. The mic opens only after the prompt's PLAYBACK_DONE and never while muted. */
bool ma_voice_core_ha_ask(ma_voice_core_t *c, const char *prompt, uint32_t now_ms);
void ma_voice_core_tap(ma_voice_core_t *c, uint32_t now_ms);    /* screen tap: cancels, never starts */
void ma_voice_core_set_mute(ma_voice_core_t *c, bool muted, uint32_t now_ms);
void ma_voice_core_set_link(ma_voice_core_t *c, bool up, uint32_t now_ms);
/** Choose the fallback brain. Copies the agent ids; applies from the next press (a running turn keeps
 *  the brain it started with). `cfg` NULL means brain Off, which is also the state after init: a miss
 *  then ends in MA_VOICE_ERR_NO_BRAIN, never in a hang. */
void ma_voice_core_set_brain(ma_voice_core_t *c, const ma_router_cfg_t *cfg);
void ma_voice_core_tone_done(ma_voice_core_t *c, ma_tone_id_t tone, uint32_t now_ms);
/** One capture frame of mono s16 PCM. Returns true when the frame belongs to the turn and must be
 *  forwarded to the sink, false when it must be dropped. */
bool ma_voice_core_frame(ma_voice_core_t *c, const int16_t *pcm, size_t samples, uint32_t now_ms);
void ma_voice_core_event(ma_voice_core_t *c, const ma_voice_evt_t *e, uint32_t now_ms);
void ma_voice_core_tick(ma_voice_core_t *c, uint32_t now_ms);

/** Move up to `max` queued actions into `out`, oldest first; returns how many. */
size_t ma_voice_core_take_actions(ma_voice_core_t *c, ma_voice_action_t *out, size_t max);

/** True once per finished turn; fills `out` with its MALAT record. */
bool ma_voice_core_take_malat(ma_voice_core_t *c, ma_voice_malat_t *out);

ma_voice_turn_state_t ma_voice_core_state(const ma_voice_core_t *c);
/** True from a press or an accepted ask until the turn is idle again. The error hold that follows a
 *  failed turn belongs to the face: the core is idle (and in_turn false) from the failing instant. */
bool ma_voice_core_in_turn(const ma_voice_core_t *c);
uint32_t ma_voice_core_turn_id(const ma_voice_core_t *c);
const ma_voice_counters_t *ma_voice_core_counters(const ma_voice_core_t *c);

/**
 * `MALAT turn=<n> outcome=<ok|cancel|error_<name>> press=0 capture_open=<ms> eos=<ms> stt_end=<ms>
 *  conv_end=<ms> tts_url=<ms> first_audio=<ms> idle=<ms> brain=<none|ha_ai|agent> brain_end=<ms|->`
 * on one line, ms after the press and `-` for a stage not reached. The line holds codes and times
 * only: never request, answer or conversation id text. tools/ci/parse_malat.py reads it. Returns the length, or -1 if it
 * does not fit in `cap` (the output is then empty).
 */
int ma_voice_format_malat(const ma_voice_malat_t *m, char *out, size_t cap);

/**
 * `MAPRIV boot_s=<n> presses=<n> turns=<n> subscriber_opens=<n> frames_sent=<n>` on one line.
 * Returns the length, or -1 if it does not fit.
 */
int ma_voice_format_mapriv(const ma_voice_counters_t *k, uint32_t boot_s, char *out, size_t cap);

#ifdef __cplusplus
}
#endif
