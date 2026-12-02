/*
 * ma_voice hub (plan 04-14): the timer core, the screen arbiter and the sleep stages, all on the voice
 * service task. Every one of them gates audio on the one mixer track and the one voice turn, so they
 * live where the turn lives; other tasks only post copies into the service queue (T-04-36).
 *
 * The pure cores (ma_timer_core, ma_screen_arbiter, ma_screen_power) are executed as tested. This file
 * only turns their actions into effects: start or stop an announcement feed, start or stop the ring
 * tone, start a turn, show or hide an agent screen, set a sleep stage.
 *
 * D-01: no device tone is played around an announcement; only HA's audio is heard. The only device
 * tone this file plays is the timer ring.
 */
#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#include "esp_log.h"
#include "ma_agent.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "ma_face.h"
#include "ma_ha_cfg.h"
#include "ma_memprobe.h"
#include "ma_screen_arbiter.h"
#include "ma_screen_power.h"
#include "ma_timer_core.h"
#include "ma_voice.h"
#include "ma_voice_priv.h"

static const char *TAG = "ma_sat";

#define RING_REPEAT_MS     1500u
#define TIMERS_PUSH_MS     1000u
#define ANN_PEND_MAX       (MA_ARB_QUEUE_MAX + 1)
#define ANN_WATCHDOG_EXTRA 8000u
#define LOG_EVERY_MS       60000u
#define SETTLE_ROUNDS      12

typedef struct {
    bool used;
    uint32_t id;
    uint32_t rate;
    uint32_t samples;
} ann_pend_t;

typedef struct {
    bool active;
    uint32_t id;
    uint32_t start_ms;
    uint32_t limit_ms;
} ann_cur_t;

#define Q_WAIT_MAX 2   /* D-02 analog: prompts held while a turn, ring or announcement owns the speaker */

typedef struct {
    bool used;
    uint32_t id;
    char text[MA_VOICE_PROMPT_MAX];   /* wiped when the item ends (HA-06 privacy) */
} q_wait_t;

typedef struct {
    uint32_t turn_edges, announces, announce_stops, rings, ring_stops, dropped;
#if CONFIG_MA_TOUCH_TRACE
    uint32_t taps, taps_wake_only; /* R1: taps that reached the hub, and those used only to wake (bench only) */
#endif
    uint32_t consent_shown, consent_answers;   /* plan 05-09: prompt opened, answers forwarded (end of the MASAT line) */
    uint32_t questions;   /* started (not in the MASAT line: its format is fixed by plan 04-14) */
} sat_counters_t;

static void settle(uint32_t now);
static void consent_sync(uint32_t now);

static ma_arb_t s_arb;
static ma_timer_core_t s_timer;
static ma_screen_power_t s_pwr;
static ma_voice_sat_ops_t s_ops;
static bool s_ready;
static int8_t s_dot_want = -1;  /* last camera stream state for the dot: -1 none */
static bool s_dot_ok = true;    /* the face accepted s_dot_want; else retried on the tick (review CR-02) */
static bool s_settling;
static bool s_cur_press;  /* the input being settled: PASS_TO_VOICE carries no press/tap flag of its own */

static q_wait_t s_qw[Q_WAIT_MAX];
static uint32_t s_qid;

static ann_pend_t s_pend[ANN_PEND_MAX];
static ann_cur_t s_ann;
static struct {
    bool playing;
    uint32_t id;
    uint32_t next_ms;
} s_ring;

static ma_voice_announce_src_t s_src;
static ma_voice_screen_sink_t s_sink;
static bool s_sink_set;
static ma_voice_consent_hook_t s_cons_hook;   /* plan 05-09: registered once by main.c */
static bool s_cons_want;                      /* presence asks for the camera prompt */
static bool s_cons_shown;                     /* the hub opened it and it has not been closed */
static void (*s_turn_hook)(bool in_turn, void *ctx);
static void *s_turn_hook_ctx;

/* The agent screen slot (ma_voice_sat_screen_request fills it on a SHOWN or HELD verdict); handed to the sink on show. */
static ma_screen_spec_t s_screen_spec;

/* The agent's screen request (plan 04-17): one at a time, handed from the ESP-Claw core task to the service
 * task. States: IDLE -> PENDING (copied, posted) -> HANDLING (the service task runs the arbiter) -> DONE
 * (verdict ready). A waiter that times out in PENDING makes it ABANDONED: the hub then drops the request
 * when it arrives (it hides nothing and shows nothing). */
typedef enum { RQ_IDLE = 0, RQ_PENDING, RQ_HANDLING, RQ_DONE, RQ_ABANDONED } rq_state_t;
static SemaphoreHandle_t s_rq_lock;
static SemaphoreHandle_t s_rq_done;
static rq_state_t s_rq_state;
static bool s_rq_gone; /* the waiter gave up while HANDLING */
static ma_screen_spec_t s_rq_spec;
static uint32_t s_rq_owner;
static ma_arb_verdict_t s_rq_verdict;

/* MASCR (plan 04-17): what became of the agent's screen requests; the capability counts invalid/truncated. */
static struct {
    uint32_t shown, held, busy, expired, dismissed, preempted;
    bool any;
    uint32_t log_ms;
} s_scr_c;

static bool s_timers_dirty;
static uint32_t s_timers_push_ms;
static uint32_t s_last_turn;
static sat_counters_t s_c;
static bool s_any;
static uint32_t s_log_ms;

/* ---- helpers ---- */

static ma_face_stage_t face_stage(ma_pwr_stage_t s)
{
    switch (s) {
    case MA_PWR_DIM:       return MA_FACE_STAGE_DIM;
    case MA_PWR_OFF:       return MA_FACE_STAGE_OFF;
    case MA_PWR_DOT_ONLY:  return MA_FACE_STAGE_DOT_ONLY;
    case MA_PWR_ACTIVE:
    default:               return MA_FACE_STAGE_ACTIVE;
    }
}

static const char *stage_name(ma_pwr_stage_t s)
{
    switch (s) {
    case MA_PWR_DIM:       return "dim";
    case MA_PWR_OFF:       return "off";
    case MA_PWR_DOT_ONLY:  return "dot";
    case MA_PWR_ACTIVE:
    default:               return "active";
    }
}

static void apply_stage(void)
{
    ma_pwr_stage_t st;
    while (ma_screen_power_take_stage(&s_pwr, &st)) {
        ma_face_set_stage(face_stage(st));
    }
}

static ma_pwr_cfg_t read_cfg(void)
{
    ma_pwr_cfg_t c = {.dim_after_ms = 120u * 1000u, .off_after_ms = 600u * 1000u};
    ma_ha_cfg_view_t v;
    if (ma_ha_cfg_get(&v) == ESP_OK) {
        c.dim_after_ms = (uint32_t)(v.screen_dim_s * 1000ul);
        c.off_after_ms = (uint32_t)(v.screen_off_s * 1000ul);
    }
    return c;
}

/* Make the screen fully awake before anything is shown on it (D-18: announcements, rings, questions
 * and agent screens wake it), and count it as activity. */
static void wake(uint32_t now)
{
    ma_screen_power_wake(&s_pwr, now);
    ma_screen_power_activity(&s_pwr, now);
    ma_screen_power_hold(&s_pwr, true, now);
    apply_stage();
}

static void push_timers(uint32_t now)
{
    ma_timer_view_t v;
    ma_timer_core_view(&s_timer, now, &v);
    ma_voice_glue_set_timers(&v);
    s_timers_dirty = false;
    s_timers_push_ms = now;
}

static ann_pend_t *pend_find(uint32_t id)
{
    for (int i = 0; i < ANN_PEND_MAX; i++) {
        if (s_pend[i].used && s_pend[i].id == id) {
            return &s_pend[i];
        }
    }
    return NULL;
}

static void finished(uint32_t id, bool played)
{
    if (s_src.finished != NULL) {
        s_src.finished(id, played);
    }
}

/* ---- announcements ---- */

/* The one place an announcement ends: `finished` is called exactly once per id. */
static void announce_end(uint32_t id, bool played, uint32_t now)
{
    if (!s_ann.active || s_ann.id != id) {
        return;  /* a late report after a stop, or for an older id */
    }
    s_ann.active = false;
    ma_voice_glue_announce(false, s_last_turn);
    finished(id, played);
    ma_arb_item_done(&s_arb, MA_ARB_ITEM_ANNOUNCE, id, now);
    ma_screen_power_activity(&s_pwr, now);
}

static void announce_start(uint32_t id, uint32_t now)
{
    ann_pend_t *p = pend_find(id);
    if (p == NULL) {
        ma_arb_item_done(&s_arb, MA_ARB_ITEM_ANNOUNCE, id, now);
        finished(id, false);
        return;
    }
    const uint32_t rate = p->rate;
    const uint32_t samples = p->samples;
    p->used = false;

    wake(now);
    ma_face_close_card();
    ma_voice_glue_announce(true, s_last_turn);
    s_ann.active = true;
    s_ann.id = id;
    s_ann.start_ms = now;
    s_ann.limit_ms = (rate > 0 ? (uint32_t)((uint64_t)samples * 1000u / rate) : 0u) + ANN_WATCHDOG_EXTRA;
    s_c.announces++;
    s_any = true;
    if (ma_voice_audio_play_source(id, rate, samples) != ESP_OK) {
        ESP_LOGW(TAG, "announce start failed");
        announce_end(id, false, now);  /* HA is never told an unplayed announcement was played */
    }
}

static void announce_stop(uint32_t id, uint32_t now)
{
    if (!s_ann.active || s_ann.id != id) {
        return;
    }
    ma_voice_audio_stop_source();
    s_c.announce_stops++;
    announce_end(id, true, now);  /* A6: HA only logs a late or missing played, so a stopped one counts as played */
}

void ma_voice_sat_announce_ready(uint32_t id, uint32_t rate, uint32_t samples, uint32_t now)
{
    if (!s_ready) {
        finished(id, false);
        return;
    }
    ann_pend_t *slot = NULL;
    for (int i = 0; i < ANN_PEND_MAX; i++) {
        if (!s_pend[i].used) {
            slot = &s_pend[i];
            break;
        }
    }
    if (slot == NULL) {
        s_c.dropped++;
        finished(id, false);
        return;
    }
    *slot = (ann_pend_t){.used = true, .id = id, .rate = rate, .samples = samples};
    ma_arb_enqueue(&s_arb, MA_ARB_ITEM_ANNOUNCE, id, now);
}

/* The queue was full when the announcement arrived: the pool slot is released without `played`. */
void ma_voice_sat_release_unposted(uint32_t id)
{
    finished(id, false);
}

void ma_voice_sat_announce_cancel(uint32_t id, uint32_t now)
{
    if (!s_ready) {
        return;
    }
    ann_pend_t *p = pend_find(id);
    if (p != NULL) {
        p->used = false;
    }
    /* The slot is already released by the pool: no finished() here. */
    ma_arb_item_cancel(&s_arb, MA_ARB_ITEM_ANNOUNCE, id, now);
}

void ma_voice_sat_feed_result(uint32_t id, bool ok, uint32_t now)
{
    if (!s_ready) {
        return;
    }
    announce_end(id, ok, now);
}

/* ---- questions (HA-06, D-21) ---- */

/* A write the compiler may not drop: a prompt does not stay in RAM after its item ends. */
static void wipe(void *p, size_t n)
{
    volatile unsigned char *v = (volatile unsigned char *)p;
    while (n-- > 0) {
        *v++ = 0;
    }
}

static q_wait_t *qw_find(uint32_t id)
{
    for (int i = 0; i < Q_WAIT_MAX; i++) {
        if (s_qw[i].used && s_qw[i].id == id) {
            return &s_qw[i];
        }
    }
    return NULL;
}

static void qw_free(q_wait_t *w)
{
    wipe(w->text, sizeof w->text);
    w->used = false;
}

static void answer_empty(uint32_t now)
{
    if (s_ops.answer_empty != NULL) {
        s_ops.answer_empty(now);
    }
}

/* The arbiter starts a prompt: the core speaks it (HA's TTS) and then listens. When the core takes it,
 * the voice edge raised inside ask calls ma_arb_voice(true), which retires the question item itself: no
 * item_done here (04-04 contract). When the core refuses, HA's script must not wait: answer empty. */
static void question_start(uint32_t id, uint32_t now)
{
    q_wait_t *w = qw_find(id);
    if (w == NULL) {
        ma_arb_item_done(&s_arb, MA_ARB_ITEM_QUESTION, id, now);
        return;
    }
    char prompt[MA_VOICE_PROMPT_MAX];
    strlcpy(prompt, w->text, sizeof prompt);
    qw_free(w);
    wake(now);
    ma_face_close_card();
    s_c.questions++;
    s_any = true;
    if (s_ops.ask == NULL || !s_ops.ask(prompt, now)) {
        answer_empty(now);
        ma_arb_item_done(&s_arb, MA_ARB_ITEM_QUESTION, id, now);
    }
    wipe(prompt, sizeof prompt);
}

void ma_voice_sat_question(const char *prompt, uint32_t now)
{
    if (!s_ready || prompt == NULL || prompt[0] == '\0') {
        answer_empty(now);
        return;
    }
    q_wait_t *slot = NULL;
    for (int i = 0; i < Q_WAIT_MAX; i++) {
        if (!s_qw[i].used) {
            slot = &s_qw[i];
            break;
        }
    }
    if (slot == NULL) {
        /* T-04-41: a third prompt replaces the oldest waiting one, which is answered empty. */
        slot = &s_qw[0];
        for (int i = 1; i < Q_WAIT_MAX; i++) {
            if ((int32_t)(s_qw[i].id - slot->id) < 0) {
                slot = &s_qw[i];
            }
        }
        ma_arb_item_cancel(&s_arb, MA_ARB_ITEM_QUESTION, slot->id, now);
        qw_free(slot);
        s_c.dropped++;
        answer_empty(now);
    }
    if (++s_qid == 0) {
        s_qid = 1;
    }
    slot->used = true;
    slot->id = s_qid;
    strlcpy(slot->text, prompt, sizeof slot->text);
    s_any = true;
    ma_arb_enqueue(&s_arb, MA_ARB_ITEM_QUESTION, slot->id, now);
    settle(now);
}

/* ---- ring ---- */

static void ring_tone(uint32_t now)
{
    (void)ma_voice_audio_play_tone(MA_TONE_TIMER);  /* the same track and user volume: volume 0 is silent */
    s_ring.next_ms = now + RING_REPEAT_MS;
}

static void ring_start(uint32_t ring_id, uint32_t now)
{
    ma_timer_core_ring_started(&s_timer, ring_id, now);
    wake(now);
    ma_face_close_card();
    s_ring.playing = true;
    s_ring.id = ring_id;
    s_c.rings++;
    s_any = true;
    s_timers_dirty = true;
    ring_tone(now);
}

static void ring_end(uint32_t now)
{
    if (!s_ring.playing) {
        return;
    }
    s_ring.playing = false;
    ma_voice_audio_flush();
    s_c.ring_stops++;
    s_timers_dirty = true;
    ma_arb_item_done(&s_arb, MA_ARB_ITEM_RING, s_ring.id, now);
    ma_screen_power_activity(&s_pwr, now);
}

static void exec_timer_acts(uint32_t now)
{
    ma_timer_act_t ta[MA_TIMER_ACTIONS_MAX];
    size_t n = ma_timer_core_take_actions(&s_timer, ta, MA_TIMER_ACTIONS_MAX);
    for (size_t i = 0; i < n; i++) {
        switch (ta[i].kind) {
        case MA_TIMER_ACT_RING_REQUEST:
            ma_arb_enqueue(&s_arb, MA_ARB_ITEM_RING, ta[i].ring_id, now);
            break;
        case MA_TIMER_ACT_RING_STOP:
            if (s_ring.playing && s_ring.id == ta[i].ring_id) {
                ring_end(now);
            } else {
                ma_arb_item_cancel(&s_arb, MA_ARB_ITEM_RING, ta[i].ring_id, now);  /* a request that never started */
            }
            break;
        case MA_TIMER_ACT_CHANGED:
            s_timers_dirty = true;
            break;
        }
    }
}

/* ---- arbiter actions ---- */

static void exec_arb_act(const ma_arb_act_t *a, uint32_t now)
{
    switch (a->kind) {
    case MA_ARB_ACT_START_ITEM:
        if (a->item == MA_ARB_ITEM_ANNOUNCE) {
            announce_start(a->id, now);
        } else if (a->item == MA_ARB_ITEM_RING) {
            ring_start(a->id, now);
        } else {
            question_start(a->id, now);
        }
        break;
    case MA_ARB_ACT_STOP_ITEM:
        if (a->item == MA_ARB_ITEM_ANNOUNCE) {
            announce_stop(a->id, now);
        }
        ma_arb_item_done(&s_arb, a->item, a->id, now);
        break;
    case MA_ARB_ACT_DROPPED:
        s_c.dropped++;
        if (a->item == MA_ARB_ITEM_ANNOUNCE) {
            ann_pend_t *p = pend_find(a->id);
            if (p != NULL) {
                p->used = false;
            }
            finished(a->id, false);  /* answer HA with nothing */
        } else if (a->item == MA_ARB_ITEM_QUESTION) {
            q_wait_t *w = qw_find(a->id);
            if (w != NULL) {
                qw_free(w);
            }
            answer_empty(now);   /* the HA script never waits on a prompt the device will not speak */
        }
        break;
    case MA_ARB_ACT_SHOW_SCREEN:
        wake(now);  /* ACTIVE before an agent screen shows: Dot-only would cover it */
        ma_face_close_card();
        if (s_sink_set && s_sink.show != NULL) {
            s_sink.show(a->screen_seq, &s_screen_spec, a->box_ms, s_sink.ctx);
        }
        break;
    case MA_ARB_ACT_HIDE_SCREEN:
        if (a->hide == MA_ARB_HIDE_EXPIRED) {
            s_scr_c.expired++;
        } else if (a->hide == MA_ARB_HIDE_DISMISSED) {
            s_scr_c.dismissed++;
        } else if (a->hide == MA_ARB_HIDE_PREEMPTED) {
            s_scr_c.preempted++;
        }
        s_scr_c.any = true;
        if (s_sink_set && s_sink.hide != NULL) {
            s_sink.hide(a->screen_seq, (int)a->hide, s_sink.ctx);
        }
        break;
    case MA_ARB_ACT_BOX_START:
        if (s_sink_set && s_sink.box_start != NULL) {
            s_sink.box_start(a->screen_seq, a->box_ms, s_sink.ctx);
        }
        break;
    case MA_ARB_ACT_START_TURN:
        if (s_ops.start_turn != NULL) {
            s_ops.start_turn(now);
        }
        break;
    case MA_ARB_ACT_PASS_TO_VOICE:
        /* The arbiter does not say whether it was a press or a tap: the input that caused it did. */
        if (s_ops.pass != NULL) {
            s_ops.pass(s_cur_press, now);
        }
        break;
    case MA_ARB_ACT_STOP_RINGING:
        ma_timer_core_stop_ringing(&s_timer, now);
        exec_timer_acts(now);  /* RING_STOP ends the ring item */
        ring_end(now);         /* and when the core had nothing to stop, the item still ends */
        break;
    }
}

/* Execute everything the cores have queued, in order, until nothing is left. Re-entry (a turn edge
 * raised by an action) only queues more actions: the outer loop picks them up. */
static void settle(uint32_t now)
{
    if (s_settling) {
        return;
    }
    s_settling = true;
    for (int r = 0; r < SETTLE_ROUNDS; r++) {
        exec_timer_acts(now);
        ma_arb_act_t aa[MA_ARB_ACTIONS_MAX];
        const size_t n = ma_arb_take_actions(&s_arb, aa, MA_ARB_ACTIONS_MAX);
        for (size_t i = 0; i < n; i++) {
            exec_arb_act(&aa[i], now);
        }
        if (n == 0) {
            break;
        }
    }
    consent_sync(now);
    exec_timer_acts(now);
    s_settling = false;
    ma_screen_power_hold(&s_pwr, ma_arb_level(&s_arb) != MA_ARB_FACE || s_cons_shown, now);
    apply_stage();
    if (s_timers_dirty) {
        push_timers(now);
    }
}

/* ---- camera consent prompt (plan 05-09, D-13, D-14) ---- */

/* The prompt outranks only the face and a silent agent screen: a voice turn, a ringing timer, an
 * announcement or an HA question owns the speaker and the screen, and the prompt waits for it. */
static bool cons_can_show(void)
{
    const ma_arb_level_t l = ma_arb_level(&s_arb);
    return l == MA_ARB_FACE || l == MA_ARB_SCREEN;
}

/* Hide a shown agent screen (preempted, never comes back) and execute what the arbiter says. */
static void cons_drop_screen(uint32_t now)
{
    if (!ma_arb_screen_shown(&s_arb)) {
        return;
    }
    ma_arb_screen_drop(&s_arb, now);
    ma_arb_act_t aa[MA_ARB_ACTIONS_MAX];
    const size_t n = ma_arb_take_actions(&s_arb, aa, MA_ARB_ACTIONS_MAX);
    for (size_t i = 0; i < n; i++) {
        exec_arb_act(&aa[i], now);
    }
}

static void cons_close(uint32_t now)
{
    if (!s_cons_shown) {
        return;
    }
    s_cons_shown = false;
    ma_face_consent_set(false);
    if (s_cons_hook.shown != NULL) {
        s_cons_hook.shown(false);   /* the 30 s window stops counting while it is hidden */
    }
    ma_screen_power_activity(&s_pwr, now);   /* the dim count restarts from the close */
}

/* Run after every input and arbiter drain (inside settle). The prompt opens when it is wanted and the level is
 * the face or an agent screen (which it replaces); it closes when the ask is withdrawn or the level rises above
 * an agent screen, and it comes back by the same rule with a fresh window (presence restarts it on shown(true)). */
static void consent_sync(uint32_t now)
{
    if (s_cons_shown) {
        if (!s_cons_want || !cons_can_show()) {
            cons_close(now);
        } else {
            cons_drop_screen(now);   /* an agent screen requested while the prompt is up does not cover it */
        }
        return;
    }
    if (!s_cons_want || !cons_can_show()) {
        return;
    }
    cons_drop_screen(now);
    wake(now);   /* ACTIVE and held before the prompt opens: a tap that only wakes a dim screen is never an answer */
    s_cons_shown = true;
    ma_face_consent_set(true);
    s_c.consent_shown++;
    s_any = true;
    if (s_cons_hook.shown != NULL) {
        s_cons_hook.shown(true);
    }
}

void ma_voice_sat_consent_ask(bool ask, uint32_t now)
{
    if (!s_ready) {
        return;
    }
    s_cons_want = ask;
    s_any = true;
    settle(now);
}

/* The face reported a tap on a button of the open prompt. Presence is told the answer first (it only
 * accepts it while the prompt is still reported visible), then that the prompt is gone. */
void ma_voice_sat_consent_answer(bool allow, uint32_t now)
{
    if (!s_ready || !s_cons_shown) {
        return;   /* a stale tap after the hub already took the prompt down */
    }
    s_cons_want = false;   /* answered: do not reopen while presence withdraws the ask */
    s_c.consent_answers++;
    s_any = true;
    if (s_cons_hook.answer != NULL) {
        s_cons_hook.answer(allow);
    }
    cons_close(now);
    settle(now);
}

/* ---- the agent screen request (plan 04-17, UI-04) ---- */

/* Service task: run the copied request through the arbiter. Only a SHOWN or HELD verdict fills the hub's
 * screen slot, which the sink's show receives when the arbiter emits SHOW_SCREEN. */
void ma_voice_sat_screen_request(uint32_t now)
{
    if (!s_ready || s_rq_lock == NULL) {
        return;
    }
    xSemaphoreTake(s_rq_lock, portMAX_DELAY);
    if (s_rq_state != RQ_PENDING) {
        if (s_rq_state == RQ_ABANDONED) {
            s_rq_state = RQ_IDLE; /* the waiter answered busy long ago: a late request shows nothing */
        }
        xSemaphoreGive(s_rq_lock);
        return;
    }
    s_rq_state = RQ_HANDLING;
    xSemaphoreGive(s_rq_lock);

    uint32_t seq = 0;
    const ma_arb_verdict_t v = ma_arb_screen_request(&s_arb, s_rq_owner, s_rq_spec.seconds, now, &seq);
    if (v != MA_ARB_SCREEN_BUSY) {
        s_screen_spec = s_rq_spec;
    }
    if (v == MA_ARB_SCREEN_SHOWN) {
        s_scr_c.shown++;
    } else if (v == MA_ARB_SCREEN_HELD) {
        s_scr_c.held++;
    } else {
        s_scr_c.busy++;
    }
    s_scr_c.any = true;
    s_any = true;

    xSemaphoreTake(s_rq_lock, portMAX_DELAY);
    if (s_rq_gone) {
        s_rq_gone = false;
        s_rq_state = RQ_IDLE;
    } else {
        s_rq_verdict = v;
        s_rq_state = RQ_DONE;
        xSemaphoreGive(s_rq_done);
    }
    xSemaphoreGive(s_rq_lock);
    settle(now);
}

ma_arb_verdict_t ma_voice_screen_request(const ma_screen_spec_t *spec, uint32_t owner_turn, uint32_t timeout_ms)
{
    if (!s_ready || s_rq_lock == NULL || spec == NULL) {
        return MA_ARB_SCREEN_BUSY;
    }
    xSemaphoreTake(s_rq_lock, portMAX_DELAY);
    if (s_rq_state != RQ_IDLE) {
        xSemaphoreGive(s_rq_lock);
        return MA_ARB_SCREEN_BUSY;
    }
    s_rq_spec = *spec;
    s_rq_owner = owner_turn;
    s_rq_gone = false;
    s_rq_state = RQ_PENDING;
    (void)xSemaphoreTake(s_rq_done, 0); /* a stale give from a request that was already answered */
    xSemaphoreGive(s_rq_lock);

    if (!ma_voice_post_screen_request()) {
        xSemaphoreTake(s_rq_lock, portMAX_DELAY);
        s_rq_state = RQ_IDLE;
        xSemaphoreGive(s_rq_lock);
        return MA_ARB_SCREEN_BUSY;
    }
    bool got = xSemaphoreTake(s_rq_done, pdMS_TO_TICKS(timeout_ms)) == pdTRUE;
    if (!got) {
        xSemaphoreTake(s_rq_lock, portMAX_DELAY);
        if (s_rq_state == RQ_PENDING) {
            s_rq_state = RQ_ABANDONED; /* the hub has not started it: it will drop it */
            xSemaphoreGive(s_rq_lock);
            return MA_ARB_SCREEN_BUSY;
        }
        xSemaphoreGive(s_rq_lock);
        got = xSemaphoreTake(s_rq_done, pdMS_TO_TICKS(250)) == pdTRUE; /* the arbiter call is under way */
    }
    xSemaphoreTake(s_rq_lock, portMAX_DELAY);
    ma_arb_verdict_t v = MA_ARB_SCREEN_BUSY;
    if (got) {
        v = s_rq_verdict;
        s_rq_state = RQ_IDLE;
    } else if (s_rq_state == RQ_DONE) {
        v = s_rq_verdict; /* finished between the two waits */
        s_rq_state = RQ_IDLE;
    } else {
        s_rq_gone = true; /* the hub resets the slot when it finishes */
    }
    xSemaphoreGive(s_rq_lock);
    return v;
}

/* ---- inputs ---- */

void ma_voice_sat_input(bool press, uint32_t now)
{
    if (!s_ready) {
        return;
    }
    s_any = true;
#if CONFIG_MA_TOUCH_TRACE
    if (!press) {
        s_c.taps++;
    }
#endif
    if (press && s_cons_shown) {
        /* An AI-button press on the open prompt is Deny (T-05-42); the normal press path then runs below. */
        s_cons_want = false;
        s_c.consent_answers++;
        if (s_cons_hook.answer != NULL) {
            s_cons_hook.answer(false);
        }
        cons_close(now);
    }
    if (press) {
        ma_screen_power_press(&s_pwr, now);  /* wakes, never consumed: it still acts */
        if (ma_face_card_open()) {
            ma_face_close_card();            /* the card closes first, then the press acts as on the face */
        }
    } else if (ma_screen_power_touch(&s_pwr, now)) {
#if CONFIG_MA_TOUCH_TRACE
        s_c.taps_wake_only++;
#endif
        apply_stage();                       /* the first touch of a sleeping screen only wakes it */
        return;
    }
    ma_screen_power_activity(&s_pwr, now);
    apply_stage();
    s_cur_press = press;
    ma_arb_input(&s_arb, press ? MA_ARB_IN_PRESS : MA_ARB_IN_TAP, now);
    settle(now);
}

void ma_voice_sat_timer_event(const ma_timer_evt_t *e, uint32_t now)
{
    if (!s_ready || e == NULL) {
        return;
    }
    s_any = true;
    ma_timer_core_event(&s_timer, e, now);
    settle(now);
}

void ma_voice_sat_turn_edge(bool in_turn, uint32_t turn_id, uint32_t now)
{
    if (!s_ready) {
        return;
    }
    s_last_turn = turn_id;
    s_c.turn_edges++;
    s_any = true;
    ma_arb_voice(&s_arb, in_turn, turn_id, now);
    ma_screen_power_activity(&s_pwr, now);
    if (s_turn_hook != NULL) {
        s_turn_hook(in_turn, s_turn_hook_ctx);
    }
    settle(now);
}

void ma_voice_sat_turn_playback(bool started, uint32_t turn_id, uint32_t now)
{
    if (!s_ready) {
        return;
    }
    ma_arb_turn_playback(&s_arb, turn_id, started, now);
    settle(now);
}

void ma_voice_sat_cfg_changed(uint32_t now)
{
    if (!s_ready) {
        return;
    }
    ma_screen_power_set_cfg(&s_pwr, read_cfg());
    ma_screen_power_tick(&s_pwr, now);
    apply_stage();
}

void ma_voice_sat_presence(ma_voice_sat_pres_t kind, bool open, uint32_t now)
{
    if (!s_ready) {
        return;
    }
    switch (kind) {
    case MA_SAT_PRES_WAKE: {
        const ma_pwr_stage_t before = ma_screen_power_stage(&s_pwr);
        ma_screen_power_wake(&s_pwr, now);
        apply_stage();
        if (before != MA_PWR_ACTIVE && ma_screen_power_stage(&s_pwr) == MA_PWR_ACTIVE) {
            ma_face_look_up();  /* D-13: a glance up for someone arriving at a sleeping screen */
        }
        break;
    }
    case MA_SAT_PRES_CLEAR:
        ma_screen_power_presence_clear(&s_pwr, now);
        apply_stage();
        break;
    case MA_SAT_PRES_CAMERA:
        ma_screen_power_camera(&s_pwr, open, now);
        s_dot_want = open ? 1 : 0;
        s_dot_ok = ma_face_set_camera_dot(open);
        apply_stage();
        break;
    }
}

/* ---- tick, log, start ---- */

static void log_masat(uint32_t now)
{
    if (!s_any || (uint32_t)(now - s_log_ms) < LOG_EVERY_MS) {
        return;
    }
    s_log_ms = now;
    s_any = false;
#if CONFIG_MA_TOUCH_TRACE
    ESP_LOGI(TAG, "MASAT turn_edges=%lu announces=%lu announce_stops=%lu rings=%lu ring_stops=%lu dropped=%lu taps=%lu taps_wake_only=%lu arb=%d stage=%s consent_shown=%lu consent_answers=%lu",
             (unsigned long)s_c.turn_edges, (unsigned long)s_c.announces, (unsigned long)s_c.announce_stops,
             (unsigned long)s_c.rings, (unsigned long)s_c.ring_stops, (unsigned long)s_c.dropped,
             (unsigned long)s_c.taps, (unsigned long)s_c.taps_wake_only, (int)ma_arb_level(&s_arb),
             stage_name(ma_screen_power_stage(&s_pwr)), (unsigned long)s_c.consent_shown,
             (unsigned long)s_c.consent_answers);
#else
    ESP_LOGI(TAG, "MASAT turn_edges=%lu announces=%lu announce_stops=%lu rings=%lu ring_stops=%lu dropped=%lu arb=%d stage=%s consent_shown=%lu consent_answers=%lu",
             (unsigned long)s_c.turn_edges, (unsigned long)s_c.announces, (unsigned long)s_c.announce_stops,
             (unsigned long)s_c.rings, (unsigned long)s_c.ring_stops, (unsigned long)s_c.dropped,
             (int)ma_arb_level(&s_arb), stage_name(ma_screen_power_stage(&s_pwr)), (unsigned long)s_c.consent_shown,
             (unsigned long)s_c.consent_answers);
#endif
}

static void log_mascr(uint32_t now)
{
    if (!s_scr_c.any || (uint32_t)(now - s_scr_c.log_ms) < LOG_EVERY_MS) {
        return;
    }
    s_scr_c.log_ms = now;
    s_scr_c.any = false;
    uint32_t invalid = 0;
    uint32_t truncated = 0;
    ma_agent_screen_stats(&invalid, &truncated);
    ESP_LOGI(TAG, "MASCR shown=%lu held=%lu busy=%lu invalid=%lu truncated=%lu expired=%lu dismissed=%lu preempted=%lu",
             (unsigned long)s_scr_c.shown, (unsigned long)s_scr_c.held, (unsigned long)s_scr_c.busy,
             (unsigned long)invalid, (unsigned long)truncated, (unsigned long)s_scr_c.expired,
             (unsigned long)s_scr_c.dismissed, (unsigned long)s_scr_c.preempted);
}

void ma_voice_sat_tick(uint32_t now)
{
    if (!s_ready) {
        return;
    }
    if (!s_dot_ok && s_dot_want >= 0) {
        s_dot_ok = ma_face_set_camera_dot(s_dot_want == 1);
    }
    ma_timer_core_tick(&s_timer, now);
    ma_arb_tick(&s_arb, now);
    ma_screen_power_tick(&s_pwr, now);

    if (s_ann.active && (uint32_t)(now - s_ann.start_ms) >= s_ann.limit_ms) {
        ESP_LOGW(TAG, "announce watchdog");
        ma_voice_audio_stop_source();
        announce_end(s_ann.id, false, now);  /* a feed that never reported is not a played one */
    }
    if (s_ring.playing && (int32_t)(now - s_ring.next_ms) >= 0) {
        ring_tone(now);
    }
    if ((uint32_t)(now - s_timers_push_ms) >= TIMERS_PUSH_MS) {
        ma_timer_view_t v;
        ma_timer_core_view(&s_timer, now, &v);
        if (v.n > 0) {
            s_timers_dirty = true;   /* once a second while a timer runs */
        } else {
            s_timers_push_ms = now;
        }
    }
    settle(now);
    log_masat(now);
    log_mascr(now);
}

void ma_voice_sat_init(const ma_voice_sat_ops_t *ops, uint32_t now)
{
    ma_mem_mark("sat.pre");
    if (ops != NULL) {
        s_ops = *ops;
    }
    ma_arb_init(&s_arb);
    s_rq_lock = xSemaphoreCreateMutex();
    s_rq_done = xSemaphoreCreateBinary();
    ma_timer_core_init(&s_timer);
    ma_screen_power_init(&s_pwr, read_cfg(), now);
    s_timers_push_ms = now;
    s_log_ms = now;
    s_scr_c.log_ms = now;
    s_ready = true;
    ma_mem_mark("sat.post");
}

/* ---- published setters ---- */

void ma_voice_set_announce_source(const ma_voice_announce_src_t *src)
{
    if (src == NULL) {
        memset(&s_src, 0, sizeof s_src);
        ma_voice_audio_source_init(NULL, NULL);
        return;
    }
    s_src = *src;
    ma_voice_audio_source_init(s_src.read, ma_voice_post_feed_result);
}

void ma_voice_set_screen_sink(const ma_voice_screen_sink_t *sink)
{
    if (sink == NULL) {
        s_sink_set = false;
        memset(&s_sink, 0, sizeof s_sink);
        return;
    }
    s_sink = *sink;
    s_sink_set = true;
}

void ma_voice_set_consent_hook(const ma_voice_consent_hook_t *hook)
{
    if (hook == NULL) {
        memset(&s_cons_hook, 0, sizeof s_cons_hook);
        return;
    }
    s_cons_hook = *hook;
}

void ma_voice_set_turn_hook(void (*fn)(bool in_turn, void *ctx), void *ctx)
{
    s_turn_hook_ctx = ctx;
    s_turn_hook = fn;
}
