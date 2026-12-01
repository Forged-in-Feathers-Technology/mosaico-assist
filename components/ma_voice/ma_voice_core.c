/* ma_voice_core: push-to-talk turn state machine. See include/ma_voice_core.h for the contract. */
#include "ma_voice_core.h"

#include <stdio.h>
#include <string.h>

#include "ma_reply.h"
#include "ma_router.h"

enum { STAGE_STT = 0, STAGE_CONV = 1, STAGE_TTS = 2, STAGE_BRAIN = 3 };

enum { BRAIN_NONE = 0, BRAIN_HA_AI = 1, BRAIN_AGENT = 2 };

static const char EMPTY[] = "";

/* end_turn flags */
#define F_UNSUB 0x1u  /* unsubscribe the active run (not on a dead link or a run HA already ended) */
#define F_CLEAR 0x2u  /* clear the captions (view flag and buffers) */
#define F_TONE  0x4u  /* play the error tone */
#define F_STOP  0x8u  /* stop playback and flush when speaking */

static bool due(uint32_t now, uint32_t deadline)
{
    return (int32_t)(now - deadline) >= 0;
}

static int32_t since_press(const ma_voice_core_t *c, uint32_t now)
{
    return (int32_t)(now - c->press_ms);
}

/* ---- action queue ---- */

static void emit(ma_voice_core_t *c, ma_voice_action_t *a)
{
    a->turn_id = c->turn_id;
    if (c->queue_len >= MA_VOICE_ACTIONS_MAX) {
        c->actions_lost++;
        return;
    }
    c->queue[c->queue_len++] = *a;
}

static void emit_kind(ma_voice_core_t *c, ma_voice_action_kind_t kind)
{
    ma_voice_action_t a;
    memset(&a, 0, sizeof a);
    a.kind = kind;
    emit(c, &a);
}

static void emit_tone(ma_voice_core_t *c, ma_tone_id_t tone)
{
    ma_voice_action_t a;
    memset(&a, 0, sizeof a);
    a.kind = MA_VOICE_ACT_PLAY_TONE;
    a.tone = tone;
    emit(c, &a);
}

static void emit_text(ma_voice_core_t *c, ma_voice_action_kind_t kind, const char *text)
{
    ma_voice_action_t a;
    memset(&a, 0, sizeof a);
    a.kind = kind;
    a.text = text;
    emit(c, &a);
}

static void emit_unsub(ma_voice_core_t *c)
{
    ma_voice_action_t a;
    memset(&a, 0, sizeof a);
    a.kind = MA_VOICE_ACT_SEND_UNSUBSCRIBE;
    a.run_id = c->run_id;
    emit(c, &a);
    c->run_unsub = true;
}

static ma_voice_turn_state_t shown_state(ma_voice_turn_state_t s)
{
    if (s == MA_VOICE_TONE_IN) {
        return MA_VOICE_LISTENING;
    }
    if (s == MA_VOICE_ENDING) {
        return MA_VOICE_THINKING;
    }
    return s;
}

static void emit_view(ma_voice_core_t *c, bool blink, bool clear)
{
    ma_voice_action_t a;
    memset(&a, 0, sizeof a);
    a.kind = MA_VOICE_ACT_VIEW;
    a.view.turn_state = shown_state(c->state);
    a.view.muted = c->muted;
    a.view.link_up = c->link_up;
    a.view.error = c->error;
    a.view.request_text = c->request_text;
    a.view.response_text = c->response_text;
    a.view.blink_mic_icon = blink;
    a.view.clear_caption = clear;
    a.view.answerer = c->answerer;
    a.view.handoff = c->handoff;
    a.view.tool_count = c->tool_count;
    a.view.tool_first = c->tool_first;
    a.view.tool_last = c->tool_last;
    a.view.origin = c->origin;
    a.view.prompt_kind = c->prompt_active ? MA_VOICE_PROMPT_QUESTION : MA_VOICE_PROMPT_NONE;
    a.view.prompt_text = c->prompt_text;
    emit(c, &a);
}

/* ---- text helpers ---- */

static void copy_text(char *dst, size_t cap, const char *src)
{
    if (src == NULL) {
        src = "";
    }
    size_t n = strlen(src);
    if (n >= cap) {
        n = cap - 1;
        while (n > 0 && ((unsigned char)src[n] & 0xC0) == 0x80) {
            n--;  /* never cut inside a UTF-8 sequence */
        }
    }
    memcpy(dst, src, n);
    dst[n] = '\0';
}

static bool blank(const char *s)
{
    for (; s != NULL && *s != '\0'; s++) {
        if (*s != ' ' && *s != '\t' && *s != '\n' && *s != '\r' && *s != '\v' && *s != '\f') {
            return false;
        }
    }
    return true;
}

/* ---- lifecycle ---- */

void ma_voice_core_cfg_default(ma_voice_core_cfg_t *cfg)
{
    cfg->listen_cap_ms = 20000;
    cfg->reply_timeout_ms = 20000;
    cfg->run_start_timeout_ms = 5000;
    cfg->capture_guard_ms = 40;
    cfg->frame_ms = 20;
    cfg->eos_mode = MA_EOS_DEFAULT;
    cfg->quick_rms_threshold = 400;
    cfg->quick_speech_frames = 3;
    cfg->quick_hangover_ms = 400;
    cfg->fallback_timeout_ms = 15000;
    cfg->reply_cap_bytes = 300;
    cfg->followup_window_ms = 180000;
}

/* ---- brain configuration ---- */

static void copy_id(char *dst, size_t cap, const char *src)
{
    size_t n = src != NULL ? strlen(src) : 0;
    if (n >= cap) {
        n = 0;  /* an id that does not fit is no id: never address a cut agent */
    }
    if (n > 0) {
        memcpy(dst, src, n);
    }
    dst[n] = '\0';
}

/* The press takes a snapshot of the configured brain: a turn keeps the brain it started with. */
static void apply_brain(ma_voice_core_t *c)
{
    memcpy(c->brain_ha, c->next_ha, sizeof c->brain_ha);
    memcpy(c->brain_auto, c->next_auto, sizeof c->brain_auto);
    memcpy(c->brain_first, c->next_first, sizeof c->brain_first);
    c->brain.brain = c->next_brain;
    c->brain.claw_ready = c->next_claw_ready;
    c->brain.ha_agent_id = c->brain_ha;
    c->brain.auto_agent_id = c->brain_auto;
    c->brain.first_agent_id = c->brain_first;
}

void ma_voice_core_set_brain(ma_voice_core_t *c, const ma_router_cfg_t *cfg)
{
    if (cfg == NULL) {
        c->next_brain = MA_BRAIN_OFF;
        c->next_claw_ready = false;
        c->next_ha[0] = '\0';
        c->next_auto[0] = '\0';
        c->next_first[0] = '\0';
        return;
    }
    c->next_brain = cfg->brain;
    c->next_claw_ready = cfg->claw_ready;
    copy_id(c->next_ha, sizeof c->next_ha, cfg->ha_agent_id);
    copy_id(c->next_auto, sizeof c->next_auto, cfg->auto_agent_id);
    copy_id(c->next_first, sizeof c->next_first, cfg->first_agent_id);
}

void ma_voice_core_init(ma_voice_core_t *c, const ma_voice_core_cfg_t *cfg)
{
    memset(c, 0, sizeof *c);
    if (cfg != NULL) {
        c->cfg = *cfg;
    } else {
        ma_voice_core_cfg_default(&c->cfg);
    }
    if (c->cfg.frame_ms == 0) {
        c->cfg.frame_ms = 20;
    }
    if (c->cfg.fallback_timeout_ms == 0) {
        c->cfg.fallback_timeout_ms = 15000;
    }
    if (c->cfg.reply_cap_bytes == 0) {
        c->cfg.reply_cap_bytes = 300;
    }
    c->state = MA_VOICE_IDLE;
    c->link_up = false;
    ma_voice_core_set_brain(c, NULL);  /* no call to set_brain: the brain is Off */
    apply_brain(c);
}

/* ---- turn helpers ---- */

static void malat_reset(ma_voice_core_t *c)
{
    memset(&c->malat, 0, sizeof c->malat);
    c->malat.turn = c->turn_id;
    c->malat.capture_open_ms = -1;
    c->malat.eos_ms = -1;
    c->malat.stt_end_ms = -1;
    c->malat.conv_end_ms = -1;
    c->malat.tts_url_ms = -1;
    c->malat.first_audio_ms = -1;
    c->malat.idle_ms = -1;
    c->malat.brain = BRAIN_NONE;
    c->malat.brain_end_ms = -1;
}

/* Leave the turn: close what is open, finalise the MALAT record, show idle. */
static void end_turn(ma_voice_core_t *c, uint32_t now, ma_voice_outcome_t outcome, ma_voice_error_t view_error,
                     unsigned flags)
{
    if (c->agent_inflight) {
        emit_kind(c, MA_VOICE_ACT_CANCEL_AGENT);  /* D-04: exactly once per in-flight request */
        c->agent_inflight = false;
    }
    if ((flags & F_STOP) && c->state == MA_VOICE_SPEAKING) {
        emit_kind(c, MA_VOICE_ACT_STOP_PLAYBACK);
    }
    if (c->capture_open) {
        emit_kind(c, MA_VOICE_ACT_CLOSE_CAPTURE);
        c->capture_open = false;
    }
    if ((flags & F_UNSUB) && c->run_active && !c->run_unsub) {
        emit_unsub(c);
    }
    if (flags & F_TONE) {
        emit_tone(c, MA_TONE_ERROR);
    }
    c->state = MA_VOICE_IDLE;
    c->run_active = false;
    c->reply_timer = false;
    c->play_timer = false;
    c->brain_timer = false;
    c->error = view_error;
    if (flags & F_CLEAR) {
        c->request_text[0] = '\0';
        c->response_text[0] = '\0';
        c->answerer = MA_VOICE_ANSWER_NONE;
        c->handoff = false;
        c->tool_count = 0;
        memset(&c->tool_first, 0, sizeof c->tool_first);
        memset(&c->tool_last, 0, sizeof c->tool_last);
    }
    c->malat.outcome = outcome;
    c->malat.idle_ms = since_press(c, now);
    c->malat_ready = true;
    if (c->pending_mute) {
        c->muted = true;
        c->pending_mute = false;
    }
    /* D-21: every question turn ends with exactly one answer, on every path, before its last view. */
    if (c->origin == MA_VOICE_ORIGIN_HA_QUESTION && !c->answer_sent) {
        emit_text(c, MA_VOICE_ACT_SEND_ANSWER, c->answer_text);
        c->answer_sent = true;
    }
    c->prompt_active = false;
    c->prompt_text[0] = '\0';
    c->q_prompting = false;
    emit_view(c, false, (flags & F_CLEAR) != 0);
    c->origin = MA_VOICE_ORIGIN_PRESS;  /* the idle view above was the turn's last; later views belong to no turn */
}

static void cancel_turn(ma_voice_core_t *c, uint32_t now)
{
    c->counters.cancels++;
    end_turn(c, now, MA_VOICE_OUTCOME_CANCEL, MA_VOICE_ERR_NONE, F_UNSUB | F_CLEAR | F_STOP);
}

/* Explicit map, never arithmetic over the two enums (Pitfall 12). */
static ma_voice_outcome_t outcome_for(ma_voice_error_t err)
{
    switch (err) {
    case MA_VOICE_ERR_NOTHING_HEARD:       return MA_VOICE_OUTCOME_ERR_NOTHING_HEARD;
    case MA_VOICE_ERR_HA_UNREACHABLE:      return MA_VOICE_OUTCOME_ERR_HA_UNREACHABLE;
    case MA_VOICE_ERR_TOO_LONG:            return MA_VOICE_OUTCOME_ERR_TOO_LONG;
    case MA_VOICE_ERR_PIPELINE_ERROR:      return MA_VOICE_OUTCOME_ERR_PIPELINE_ERROR;
    case MA_VOICE_ERR_REPLY_AUDIO_FAILED:  return MA_VOICE_OUTCOME_ERR_REPLY_AUDIO_FAILED;
    case MA_VOICE_ERR_BUSY:                return MA_VOICE_OUTCOME_ERR_BUSY;
    case MA_VOICE_ERR_NO_BRAIN:            return MA_VOICE_OUTCOME_ERR_NO_BRAIN;
    case MA_VOICE_ERR_AGENT_NO_KEY:        return MA_VOICE_OUTCOME_ERR_AGENT_NO_KEY;
    case MA_VOICE_ERR_AGENT_KEY_REJECTED:  return MA_VOICE_OUTCOME_ERR_AGENT_KEY_REJECTED;
    case MA_VOICE_ERR_AGENT_UNREACHABLE:   return MA_VOICE_OUTCOME_ERR_AGENT_UNREACHABLE;
    case MA_VOICE_ERR_AGENT_TIMEOUT:       return MA_VOICE_OUTCOME_ERR_AGENT_TIMEOUT;
    case MA_VOICE_ERR_HA_AI_FAILED:        return MA_VOICE_OUTCOME_ERR_HA_AI_FAILED;
    case MA_VOICE_ERR_NONE:
    default:                               return MA_VOICE_OUTCOME_OK;
    }
}

/* D-18a: every error is the low tone plus an error line id, never a TTS round trip. */
static void fail(ma_voice_core_t *c, uint32_t now, ma_voice_error_t err)
{
    unsigned flags = F_UNSUB | F_TONE | F_STOP;
    if (err != MA_VOICE_ERR_REPLY_AUDIO_FAILED) {
        flags |= F_CLEAR;  /* the failed-reply caption stays: the response text is still worth reading */
    }
    end_turn(c, now, outcome_for(err), err, flags);
}

/* The part of a turn start that press and question share. */
static void turn_reset(ma_voice_core_t *c, uint32_t now, ma_voice_origin_t origin)
{
    c->turn_id++;
    c->counters.turns_started++;
    apply_brain(c);
    c->origin = origin;
    c->q_prompting = false;
    c->prompt_active = false;
    c->prompt_text[0] = '\0';
    c->answer_text[0] = '\0';
    c->answer_sent = false;
    c->answerer = MA_VOICE_ANSWER_NONE;
    c->handoff = false;
    c->brain_kind = BRAIN_NONE;
    c->brain_timer = false;
    c->agent_inflight = false;
    c->reply_seen = false;
    c->tool_count = 0;
    memset(&c->tool_first, 0, sizeof c->tool_first);
    memset(&c->tool_last, 0, sizeof c->tool_last);
    c->press_ms = now;
    c->error = MA_VOICE_ERR_NONE;
    c->request_text[0] = '\0';
    c->response_text[0] = '\0';
    c->url[0] = '\0';
    malat_reset(c);
}

/* The listening leg, state side: the press and the question after its prompt run exactly the same code (D-03). */
static void listen_setup(ma_voice_core_t *c, uint32_t now)
{
    c->state = MA_VOICE_TONE_IN;
    c->stt_start_ms = now;
    c->tone_done_seen = false;
    c->capture_open = false;
    c->reply_timer = false;
    c->play_timer = false;
    c->stage = STAGE_STT;
    c->run_active = true;
    c->run_started = false;
    c->run_unsub = false;
    c->run_id = 0;
    c->handler_id = 0;
    c->have_text = false;
    c->gate_speech_run = 0;
    c->gate_silence_ms = 0;
    c->gate_armed = false;
}

/* The listening leg, action side: the listen tone, then the run request. */
static void listen_emit(ma_voice_core_t *c)
{
    emit_tone(c, MA_TONE_LISTEN);
    emit_kind(c, MA_VOICE_ACT_SEND_RUN_STT);
}

static void start_turn(ma_voice_core_t *c, uint32_t now)
{
    turn_reset(c, now, MA_VOICE_ORIGIN_PRESS);
    listen_setup(c, now);
    emit_view(c, false, true);
    listen_emit(c);
}

/* Capture is over (HA's vad end, the cap or the Quick gate): stop the stream and wait for the text. */
static void finish_capture(ma_voice_core_t *c, uint32_t now)
{
    if (c->capture_open) {
        emit_kind(c, MA_VOICE_ACT_CLOSE_CAPTURE);
        c->capture_open = false;
    }
    emit_kind(c, MA_VOICE_ACT_SEND_END_OF_AUDIO);
    emit_tone(c, MA_TONE_END);
    c->state = MA_VOICE_ENDING;
    c->malat.eos_ms = since_press(c, now);
    c->reply_timer = true;
    c->reply_deadline_ms = now + c->cfg.reply_timeout_ms;
    emit_view(c, false, false);
}

/* ---- inputs ---- */

void ma_voice_core_press(ma_voice_core_t *c, uint32_t now_ms)
{
    c->counters.presses++;
    if (c->state != MA_VOICE_IDLE) {
        cancel_turn(c, now_ms);  /* D-06: a press never starts a new turn while one is running */
        return;
    }
    if (c->muted) {
        emit_view(c, true, false);  /* ignored: the mic icon blinks once, no tone */
        return;
    }
    if (!c->link_up) {
        emit_tone(c, MA_TONE_ERROR);  /* error tone, no turn, face unchanged */
        return;
    }
    start_turn(c, now_ms);
}

bool ma_voice_core_ha_ask(ma_voice_core_t *c, const char *prompt, uint32_t now_ms)
{
    if (c->state != MA_VOICE_IDLE || !c->link_up || prompt == NULL || blank(prompt)) {
        return false;  /* nothing started, nothing emitted: the hub answers the helper itself */
    }
    turn_reset(c, now_ms, MA_VOICE_ORIGIN_HA_QUESTION);
    copy_text(c->prompt_text, sizeof c->prompt_text, prompt);
    c->prompt_active = true;
    c->q_prompting = true;
    c->state = MA_VOICE_THINKING;  /* the TTS stage of a press turn, entered directly: HA's own voice speaks the prompt */
    c->stage = STAGE_TTS;
    c->run_active = true;
    c->run_started = false;
    c->run_unsub = false;
    c->run_id = 0;
    c->handler_id = 0;
    c->have_text = false;
    c->reply_timer = true;
    c->reply_deadline_ms = now_ms + c->cfg.reply_timeout_ms;
    emit_view(c, false, true);
    emit_text(c, MA_VOICE_ACT_SEND_RUN_TTS, c->prompt_text);
    return true;
}

void ma_voice_core_tap(ma_voice_core_t *c, uint32_t now_ms)
{
    if (c->state != MA_VOICE_IDLE) {
        cancel_turn(c, now_ms);  /* D-02: a tap can cancel, it never starts a turn */
    }
}

void ma_voice_core_set_mute(ma_voice_core_t *c, bool muted, uint32_t now_ms)
{
    if (muted) {
        if (c->muted || c->pending_mute) {
            return;
        }
        if (c->state == MA_VOICE_TONE_IN || c->state == MA_VOICE_LISTENING) {
            c->muted = true;  /* the mic must stop: cancel, and the idle view then shows muted */
            cancel_turn(c, now_ms);
        } else if (c->state != MA_VOICE_IDLE) {
            c->pending_mute = true;  /* applied when the turn returns to idle */
        } else {
            c->muted = true;
            c->error = MA_VOICE_ERR_NONE;
            emit_view(c, false, false);
        }
        return;
    }
    if (c->pending_mute) {
        c->pending_mute = false;
        return;
    }
    if (c->muted) {
        c->muted = false;
        c->error = MA_VOICE_ERR_NONE;
        emit_view(c, false, false);
    }
}

void ma_voice_core_set_link(ma_voice_core_t *c, bool up, uint32_t now_ms)
{
    if (c->link_up == up) {
        return;
    }
    c->link_up = up;
    if (!up && c->state != MA_VOICE_IDLE) {
        /* Link lost mid-turn: abort with the error tone. No unsubscribe on a dead link. */
        end_turn(c, now_ms, MA_VOICE_OUTCOME_ERR_HA_UNREACHABLE, MA_VOICE_ERR_NONE, F_CLEAR | F_TONE | F_STOP);
        return;
    }
    emit_view(c, false, false);
}

void ma_voice_core_tone_done(ma_voice_core_t *c, ma_tone_id_t tone, uint32_t now_ms)
{
    if (tone != MA_TONE_LISTEN || c->state != MA_VOICE_TONE_IN || c->tone_done_seen) {
        return;
    }
    c->tone_done_seen = true;
    c->open_at_ms = now_ms + c->cfg.capture_guard_ms;
}

bool ma_voice_core_frame(ma_voice_core_t *c, const int16_t *pcm, size_t samples, uint32_t now_ms)
{
    if (c->state != MA_VOICE_LISTENING || !c->capture_open || pcm == NULL || samples == 0) {
        return false;
    }
    c->counters.frames_forwarded++;
    if (c->cfg.eos_mode == MA_EOS_QUICK) {
        /* PR-01: RMS in integer arithmetic. speech <=> mean square > threshold^2, strictly, so a frame
         * whose RMS equals the threshold is silence. */
        uint64_t sumsq = 0;
        for (size_t i = 0; i < samples; i++) {
            const int64_t v = pcm[i];
            sumsq += (uint64_t)(v * v);
        }
        const bool speech = sumsq > (uint64_t)c->cfg.quick_rms_threshold * c->cfg.quick_rms_threshold * samples;
        if (speech) {
            c->gate_silence_ms = 0;
            if (++c->gate_speech_run >= c->cfg.quick_speech_frames) {
                c->gate_armed = true;
            }
        } else if (!c->gate_armed) {
            c->gate_speech_run = 0;  /* the speech frames must be consecutive */
        } else {
            c->gate_silence_ms += c->cfg.frame_ms;
            if (c->gate_silence_ms >= c->cfg.quick_hangover_ms) {
                finish_capture(c, now_ms);  /* the frame itself is the last one of the stream */
            }
        }
    }
    return true;
}

void ma_voice_core_tick(ma_voice_core_t *c, uint32_t now_ms)
{
    if ((c->state == MA_VOICE_TONE_IN || c->state == MA_VOICE_LISTENING) && !c->run_started &&
        now_ms - c->stt_start_ms >= c->cfg.run_start_timeout_ms) {
        fail(c, now_ms, MA_VOICE_ERR_HA_UNREACHABLE);  /* checked first: never open capture for a dead HA */
        return;
    }
    switch (c->state) {
    case MA_VOICE_TONE_IN:
        if (c->tone_done_seen && due(now_ms, c->open_at_ms)) {
            c->state = MA_VOICE_LISTENING;
            c->capture_open = true;
            c->capture_open_abs_ms = now_ms;
            c->malat.capture_open_ms = since_press(c, now_ms);
            c->counters.subscriber_opens++;
            emit_kind(c, MA_VOICE_ACT_OPEN_CAPTURE);
        }
        break;
    case MA_VOICE_LISTENING:
        if (now_ms - c->capture_open_abs_ms >= c->cfg.listen_cap_ms) {
            finish_capture(c, now_ms);  /* VOX-03: the 20 s cap */
        }
        break;
    case MA_VOICE_ENDING:
    case MA_VOICE_THINKING:
        if (c->brain_timer && due(now_ms, c->brain_deadline_ms)) {
            fail(c, now_ms, MA_VOICE_ERR_AGENT_TIMEOUT);  /* D-04; checked before the reply timer (Pitfall 4) */
            break;
        }
        if (c->reply_timer && due(now_ms, c->reply_deadline_ms)) {
            fail(c, now_ms, MA_VOICE_ERR_TOO_LONG);
        }
        break;
    case MA_VOICE_SPEAKING:
        if (c->play_timer && due(now_ms, c->play_deadline_ms)) {
            fail(c, now_ms, MA_VOICE_ERR_REPLY_AUDIO_FAILED);  /* the player never started */
        }
        break;
    default:
        break;
    }
}

static void on_stt_text(ma_voice_core_t *c, const ma_voice_evt_t *e, uint32_t now)
{
    if (c->state == MA_VOICE_LISTENING) {
        finish_capture(c, now);
    }
    if (c->state != MA_VOICE_ENDING) {
        return;
    }
    copy_text(c->request_text, sizeof c->request_text, e->text);
    c->have_text = true;
    c->malat.stt_end_ms = since_press(c, now);
    if (blank(e->text)) {
        fail(c, now, MA_VOICE_ERR_NOTHING_HEARD);
        return;
    }
    if (c->origin == MA_VOICE_ORIGIN_HA_QUESTION) {
        /* D-21: the transcript goes back to HA's helper and nowhere else: no router, no brain, no TTS. */
        copy_text(c->answer_text, sizeof c->answer_text, e->text);
        c->prompt_active = false;
        c->prompt_text[0] = '\0';
        c->state = MA_VOICE_THINKING;
        emit_view(c, false, false);  /* the transcript as the request (Layout H) */
        end_turn(c, now, MA_VOICE_OUTCOME_OK, MA_VOICE_ERR_NONE, F_UNSUB);
        return;
    }
    c->state = MA_VOICE_THINKING;
    emit_view(c, false, false);
}

/* The prompt of a question has played: listen exactly as after a press, unless the mic is muted (D-03). */
static void on_prompt_done(ma_voice_core_t *c, uint32_t now)
{
    c->q_prompting = false;
    if (c->muted || c->pending_mute) {
        /* mute is the user's master: no tone, no capture; the icon blinks once and HA gets an empty answer */
        emit_view(c, true, false);
        end_turn(c, now, MA_VOICE_OUTCOME_OK, MA_VOICE_ERR_NONE, 0);
        return;
    }
    if (c->run_active && !c->run_unsub) {
        emit_unsub(c);  /* the prompt's TTS run is still open: close it before the STT run */
    }
    listen_setup(c, now);
    emit_view(c, false, false);  /* LISTENING, the prompt still on show */
    listen_emit(c);
}

/* Speak `text` through the TTS run: the same tail for HA's own text and for a brain's reply. */
static void begin_tts(ma_voice_core_t *c)
{
    c->stage = STAGE_TTS;
    c->run_active = true;
    c->run_started = false;
    c->run_unsub = false;
    c->run_id = 0;
    emit_text(c, MA_VOICE_ACT_SEND_RUN_TTS, c->response_text);
    emit_view(c, false, false);
}

/* The brain's answer is here: it is cut for the ear (D-06), remembered for a follow-up (D-07), the brain
 * timer stops and the TTS leg gets its own 20 s (D-04). Returns false when nothing speakable is left. */
static bool brain_speak(ma_voice_core_t *c, uint32_t now, const char *text, const char *conversation_id)
{
    if (ma_reply_trim(text, c->cfg.reply_cap_bytes, c->response_text, sizeof c->response_text) == 0) {
        c->response_text[0] = '\0';
        return false;
    }
    c->brain_timer = false;
    c->reply_seen = true;
    c->reply_timer = true;
    c->reply_deadline_ms = now + c->cfg.reply_timeout_ms;
    ma_reply_carry_store(&c->carry, c->brain_kind, c->brain_agent_id, c->request_text, c->response_text,
                         conversation_id, now + c->cfg.followup_window_ms);
    begin_tts(c);
    return true;
}

static void enter_brain(ma_voice_core_t *c, uint32_t now, int kind, ma_voice_answerer_t who)
{
    c->answerer = who;
    c->handoff = true;
    c->brain_kind = kind;
    c->brain_agent_id[0] = '\0';
    c->malat.brain = kind;
    c->stage = STAGE_BRAIN;
    c->reply_timer = false;  /* the 20 s reply timer does not cover the brain stage */
    c->brain_timer = true;
    c->brain_deadline_ms = now + c->cfg.fallback_timeout_ms;
    emit_view(c, false, false);
}

static void on_brain_conv_result(ma_voice_core_t *c, const ma_voice_evt_t *e, uint32_t now)
{
    if (c->brain_kind != BRAIN_HA_AI) {
        return;
    }
    c->malat.brain_end_ms = since_press(c, now);
    if ((e->response_type != NULL && strcmp(e->response_type, "error") == 0) || blank(e->speech)) {
        fail(c, now, MA_VOICE_ERR_HA_AI_FAILED);
        return;
    }
    if (!brain_speak(c, now, e->speech, e->conversation_id)) {
        fail(c, now, MA_VOICE_ERR_HA_AI_FAILED);
    }
}

static void on_conv_result(ma_voice_core_t *c, const ma_voice_evt_t *e, uint32_t now)
{
    if (c->state != MA_VOICE_THINKING) {
        return;
    }
    if (c->stage == STAGE_BRAIN) {
        on_brain_conv_result(c, e, now);
        return;
    }
    if (c->stage != STAGE_CONV) {
        return;
    }
    c->malat.conv_end_ms = since_press(c, now);
    ma_router_input_t in = {.speech = e->speech, .response_type = e->response_type, .code = e->code};
    const ma_route_decision_t d = ma_router_route(&in, &c->brain);
    switch (d.route) {
    case MA_ROUTE_SPEAK_HA:
        c->answerer = MA_VOICE_ANSWER_HA;
        if (blank(e->speech)) {
            end_turn(c, now, MA_VOICE_OUTCOME_OK, MA_VOICE_ERR_NONE, 0);  /* nothing to say */
            return;
        }
        copy_text(c->response_text, sizeof c->response_text, e->speech);  /* spoken as written (D-01): never trimmed */
        begin_tts(c);
        return;
    case MA_ROUTE_HANDOFF_CLAW: {
        enter_brain(c, now, BRAIN_AGENT, MA_VOICE_ANSWER_AGENT);
        /* D-07: inside the window the agent also gets the last request and answer; nothing else is carried */
        ma_reply_carry_compose(ma_reply_carry_valid(&c->carry, BRAIN_AGENT, EMPTY, now) ? &c->carry : NULL,
                               c->request_text, c->agent_text, sizeof c->agent_text);
        c->agent_inflight = true;
        emit_text(c, MA_VOICE_ACT_HANDOFF_AGENT, c->agent_text);
        return;
    }
    case MA_ROUTE_HANDOFF_HA_AI: {
        enter_brain(c, now, BRAIN_HA_AI, MA_VOICE_ANSWER_HA_AI);
        copy_id(c->brain_agent_id, sizeof c->brain_agent_id, d.agent_id);
        ma_voice_action_t a;
        memset(&a, 0, sizeof a);
        a.kind = MA_VOICE_ACT_SEND_CONVERSATION;
        a.text = c->request_text;
        a.agent_id = d.agent_id;
        /* WR-04: the id goes back only to the agent that returned it; switching agents starts afresh */
        a.conversation_id = ma_reply_carry_valid(&c->carry, BRAIN_HA_AI, c->brain_agent_id, now) ? c->carry.conversation_id
                                                                                                  : EMPTY;
        emit(c, &a);
        return;
    }
    case MA_ROUTE_FAIL:
    default:
        fail(c, now, d.fail == MA_ROUTE_FAIL_NO_KEY ? MA_VOICE_ERR_AGENT_NO_KEY : MA_VOICE_ERR_NO_BRAIN);
        return;
    }
}

static void on_agent_reply(ma_voice_core_t *c, const ma_voice_evt_t *e, uint32_t now)
{
    if (c->state != MA_VOICE_THINKING || c->stage != STAGE_BRAIN || c->brain_kind != BRAIN_AGENT) {
        return;
    }
    c->agent_inflight = false;  /* answered: nothing left to cancel */
    c->malat.brain_end_ms = since_press(c, now);
    if (blank(e->text)) {
        fail(c, now, MA_VOICE_ERR_AGENT_UNREACHABLE);
        return;
    }
    if (!brain_speak(c, now, e->text, NULL)) {
        fail(c, now, MA_VOICE_ERR_AGENT_UNREACHABLE);
    }
}

static void on_agent_error(ma_voice_core_t *c, const ma_voice_evt_t *e, uint32_t now)
{
    if (c->state != MA_VOICE_THINKING || c->stage != STAGE_BRAIN || c->brain_kind != BRAIN_AGENT) {
        return;
    }
    c->agent_inflight = false;
    ma_voice_error_t err = MA_VOICE_ERR_AGENT_UNREACHABLE;
    if (e->error == MA_VOICE_ERR_AGENT_KEY_REJECTED || e->error == MA_VOICE_ERR_AGENT_NO_KEY) {
        err = e->error;
    }
    fail(c, now, err);
}

static void copy_tool(ma_voice_tool_t *dst, const ma_voice_tool_t *src)
{
    dst->kind = src->kind;
    memcpy(dst->name, src->name, sizeof dst->name);
    dst->name[sizeof dst->name - 1] = '\0';
    memcpy(dst->outcome, src->outcome, sizeof dst->outcome);
    dst->outcome[sizeof dst->outcome - 1] = '\0';
}

/* UI-SPEC: the records stay as they were once the response is visible; the count still moves. */
static void on_agent_tool(ma_voice_core_t *c, const ma_voice_evt_t *e)
{
    if (!c->handoff || c->answerer != MA_VOICE_ANSWER_AGENT || e->tool == NULL) {
        return;
    }
    if (c->tool_count < 255) {
        c->tool_count++;
    }
    if (c->reply_seen) {
        return;
    }
    if (c->tool_count == 1) {
        copy_tool(&c->tool_first, e->tool);
    }
    copy_tool(&c->tool_last, e->tool);
    emit_view(c, false, false);
}

static void on_run_end(ma_voice_core_t *c, uint32_t now)
{
    switch (c->state) {
    case MA_VOICE_TONE_IN:
    case MA_VOICE_LISTENING:
        c->run_active = false;
        fail(c, now, MA_VOICE_ERR_PIPELINE_ERROR);  /* the run ended before it heard anything */
        break;
    case MA_VOICE_ENDING:
        c->run_active = false;
        fail(c, now, MA_VOICE_ERR_NOTHING_HEARD);  /* run-end without a transcript */
        break;
    case MA_VOICE_THINKING:
        if (c->stage == STAGE_STT && c->have_text) {
            c->run_active = false;
            ma_voice_action_t a;
            memset(&a, 0, sizeof a);
            a.kind = MA_VOICE_ACT_SEND_CONVERSATION;
            a.text = c->request_text;
            a.agent_id = MA_ROUTER_BUILTIN_AGENT;  /* D-18: step 1 is always the built-in intent engine */
            a.conversation_id = EMPTY;
            emit(c, &a);
            c->stage = STAGE_CONV;
        } else if (c->stage == STAGE_TTS) {
            c->run_active = false;
            fail(c, now, MA_VOICE_ERR_REPLY_AUDIO_FAILED);  /* the TTS run ended without a url */
        }
        break;
    case MA_VOICE_SPEAKING:
        c->run_active = false;
        break;
    default:
        break;
    }
}

void ma_voice_core_event(ma_voice_core_t *c, const ma_voice_evt_t *e, uint32_t now_ms)
{
    if (c->state == MA_VOICE_IDLE || e->turn_id != c->turn_id) {
        c->counters.stale_events_dropped++;  /* T-02-05: the fence */
        return;
    }
    switch (e->kind) {
    case MA_VOICE_EVT_RUN_STARTED:
        if (c->run_active && !c->run_started && c->state != MA_VOICE_SPEAKING) {
            c->run_started = true;
            c->run_id = e->run_id;
            c->handler_id = e->handler_id;
        }
        break;
    case MA_VOICE_EVT_VAD_END:
        if (c->state == MA_VOICE_LISTENING) {
            finish_capture(c, now_ms);
        }
        break;
    case MA_VOICE_EVT_STT_TEXT:
        on_stt_text(c, e, now_ms);
        break;
    case MA_VOICE_EVT_RUN_END:
        on_run_end(c, now_ms);
        break;
    case MA_VOICE_EVT_RUN_ERROR:
        if (c->state == MA_VOICE_THINKING && c->stage == STAGE_BRAIN) {
            if (c->brain_kind == BRAIN_HA_AI) {
                fail(c, now_ms, MA_VOICE_ERR_HA_AI_FAILED);  /* the second conversation request failed */
            }
            break;  /* an ESP-Claw turn has no HA run: nothing of ours ended */
        }
        if (c->state != MA_VOICE_SPEAKING) {  /* once the reply plays, the run is over */
            c->run_active = false;            /* HA ended it: nothing to unsubscribe */
            fail(c, now_ms, e->code != NULL && strcmp(e->code, "stt-no-text-recognized") == 0
                                ? MA_VOICE_ERR_NOTHING_HEARD
                                : MA_VOICE_ERR_PIPELINE_ERROR);
        }
        break;
    case MA_VOICE_EVT_BUSY:
        c->capture_open = false;  /* the hub refused: nothing is open, nothing to close */
        fail(c, now_ms, MA_VOICE_ERR_BUSY);
        break;
    case MA_VOICE_EVT_PLAYBACK_FAILED:
        if (c->state == MA_VOICE_SPEAKING) {
            fail(c, now_ms, MA_VOICE_ERR_REPLY_AUDIO_FAILED);
        }
        break;
    case MA_VOICE_EVT_CONV_RESULT:
        on_conv_result(c, e, now_ms);
        break;
    case MA_VOICE_EVT_AGENT_REPLY:
        on_agent_reply(c, e, now_ms);
        break;
    case MA_VOICE_EVT_AGENT_TOOL:
        on_agent_tool(c, e);
        break;
    case MA_VOICE_EVT_AGENT_ERROR:
        on_agent_error(c, e, now_ms);
        break;
    case MA_VOICE_EVT_TTS_URL:
        if (c->state == MA_VOICE_THINKING && c->stage == STAGE_TTS) {
            if (e->url == NULL || e->url[0] == '\0' || strlen(e->url) >= sizeof c->url) {
                fail(c, now_ms, MA_VOICE_ERR_REPLY_AUDIO_FAILED);  /* a cut URL would fetch the wrong thing */
                break;
            }
            copy_text(c->url, sizeof c->url, e->url);
            c->malat.tts_url_ms = since_press(c, now_ms);
            c->state = MA_VOICE_SPEAKING;
            c->reply_timer = false;
            c->play_timer = true;
            c->play_deadline_ms = now_ms + c->cfg.reply_timeout_ms;
            ma_voice_action_t a;
            memset(&a, 0, sizeof a);
            a.kind = MA_VOICE_ACT_PLAY_URL;
            a.url = c->url;
            emit(c, &a);
        }
        break;
    case MA_VOICE_EVT_PLAYBACK_STARTED:
        if (c->state == MA_VOICE_SPEAKING) {
            c->malat.first_audio_ms = since_press(c, now_ms);
            c->play_timer = false;
            emit_view(c, false, false);
        }
        break;
    case MA_VOICE_EVT_PLAYBACK_DONE:
        if (c->state == MA_VOICE_SPEAKING) {
            if (c->q_prompting) {
                on_prompt_done(c, now_ms);
            } else {
                end_turn(c, now_ms, MA_VOICE_OUTCOME_OK, MA_VOICE_ERR_NONE, 0);
            }
        }
        break;
    default:
        break;
    }
}

/* ---- outputs ---- */

size_t ma_voice_core_take_actions(ma_voice_core_t *c, ma_voice_action_t *out, size_t max)
{
    size_t n = c->queue_len < max ? c->queue_len : max;
    memcpy(out, c->queue, n * sizeof *out);
    memmove(c->queue, c->queue + n, (c->queue_len - n) * sizeof *c->queue);
    c->queue_len -= n;
    return n;
}

bool ma_voice_core_take_malat(ma_voice_core_t *c, ma_voice_malat_t *out)
{
    if (!c->malat_ready) {
        return false;
    }
    *out = c->malat;
    c->malat_ready = false;
    return true;
}

ma_voice_turn_state_t ma_voice_core_state(const ma_voice_core_t *c)
{
    return c->state;
}

bool ma_voice_core_in_turn(const ma_voice_core_t *c)
{
    return c->state != MA_VOICE_IDLE;
}

uint32_t ma_voice_core_turn_id(const ma_voice_core_t *c)
{
    return c->turn_id;
}

const ma_voice_counters_t *ma_voice_core_counters(const ma_voice_core_t *c)
{
    return &c->counters;
}

/* ---- formatters ---- */

static const char *outcome_name(ma_voice_outcome_t o)
{
    static const char *const names[] = {"ok",
                                        "cancel",
                                        "error_nothing_heard",
                                        "error_ha_unreachable",
                                        "error_too_long",
                                        "error_pipeline_error",
                                        "error_reply_audio_failed",
                                        "error_busy",
                                        "error_no_brain",
                                        "error_agent_no_key",
                                        "error_agent_key_rejected",
                                        "error_agent_unreachable",
                                        "error_agent_timeout",
                                        "error_ha_ai_failed"};
    return (unsigned)o < sizeof names / sizeof names[0] ? names[o] : "error_unknown";
}

static void put_ms(char *out, size_t cap, int32_t v)
{
    if (v < 0) {
        snprintf(out, cap, "-");
    } else {
        snprintf(out, cap, "%ld", (long)v);
    }
}

int ma_voice_format_malat(const ma_voice_malat_t *m, char *out, size_t cap)
{
    char f[7][16];
    put_ms(f[0], sizeof f[0], m->capture_open_ms);
    put_ms(f[1], sizeof f[1], m->eos_ms);
    put_ms(f[2], sizeof f[2], m->stt_end_ms);
    put_ms(f[3], sizeof f[3], m->conv_end_ms);
    put_ms(f[4], sizeof f[4], m->tts_url_ms);
    put_ms(f[5], sizeof f[5], m->first_audio_ms);
    put_ms(f[6], sizeof f[6], m->idle_ms);
    char be[16];
    put_ms(be, sizeof be, m->brain_end_ms);
    const char *const brain = m->brain == BRAIN_AGENT ? "agent" : m->brain == BRAIN_HA_AI ? "ha_ai" : "none";
    int n = snprintf(out, cap,
                     "MALAT turn=%lu outcome=%s press=0 capture_open=%s eos=%s stt_end=%s conv_end=%s tts_url=%s "
                     "first_audio=%s idle=%s brain=%s brain_end=%s",
                     (unsigned long)m->turn, outcome_name(m->outcome), f[0], f[1], f[2], f[3], f[4], f[5], f[6], brain,
                     be);
    if (n < 0 || (size_t)n >= cap) {
        if (cap > 0) {
            out[0] = '\0';
        }
        return -1;
    }
    return n;
}

int ma_voice_format_mapriv(const ma_voice_counters_t *k, uint32_t boot_s, char *out, size_t cap)
{
    int n = snprintf(out, cap, "MAPRIV boot_s=%lu presses=%lu turns=%lu subscriber_opens=%lu frames_sent=%lu",
                     (unsigned long)boot_s, (unsigned long)k->presses, (unsigned long)k->turns_started,
                     (unsigned long)k->subscriber_opens, (unsigned long)k->frames_forwarded);
    if (n < 0 || (size_t)n >= cap) {
        if (cap > 0) {
            out[0] = '\0';
        }
        return -1;
    }
    return n;
}
