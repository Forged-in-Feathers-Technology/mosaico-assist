/* ma_timer_core: see include/ma_timer_core.h. Pure C, fixed arrays, no allocation. */
#include "ma_timer_core.h"

#include <string.h>

enum { S_RUNNING = 0, S_DUE = 1, S_RINGING = 2 };
enum { P_IDLE = 0, P_REQUESTED = 1, P_ACTIVE = 2 };

static void copy_str(char *dst, size_t cap, const char *src)
{
    size_t n = 0;
    while (n + 1 < cap && src[n] != '\0') {
        dst[n] = src[n];
        n++;
    }
    memset(dst + n, 0, cap - n);
}

static bool str_eq_cut(const char *stored, const char *in)
{
    char cut[MA_TIMER_ID_MAX];
    copy_str(cut, sizeof cut, in);
    return strcmp(stored, cut) == 0;
}

static void push(ma_timer_core_t *t, ma_timer_act_kind_t kind, uint32_t ring_id)
{
    if (kind == MA_TIMER_ACT_CHANGED && t->q_n > 0 && t->q[t->q_n - 1].kind == MA_TIMER_ACT_CHANGED) {
        return; /* coalesce */
    }
    if (t->q_n >= MA_TIMER_ACTIONS_MAX) {
        t->counters.actions_dropped++;
        return;
    }
    t->q[t->q_n].kind = kind;
    t->q[t->q_n].ring_id = ring_id;
    t->q_n++;
}

static int find(const ma_timer_core_t *t, const char *id)
{
    for (int i = 0; i < MA_TIMER_TRACKED; i++) {
        if (t->slot[i].used && str_eq_cut(t->slot[i].id, id)) {
            return i;
        }
    }
    return -1;
}

static bool rung_has(const ma_timer_core_t *t, const char *id)
{
    for (int i = 0; i < MA_TIMER_RUNG_MEMORY; i++) {
        if (t->rung[i][0] != '\0' && str_eq_cut(t->rung[i], id)) {
            return true;
        }
    }
    return false;
}

static void rung_forget(ma_timer_core_t *t, const char *id)
{
    for (int i = 0; i < MA_TIMER_RUNG_MEMORY; i++) {
        if (t->rung[i][0] != '\0' && str_eq_cut(t->rung[i], id)) {
            memset(t->rung[i], 0, sizeof t->rung[i]);
        }
    }
}

static void rung_remember(ma_timer_core_t *t, const char *id)
{
    copy_str(t->rung[t->rung_next], sizeof t->rung[0], id);
    t->rung_next = (uint8_t)((t->rung_next + 1u) % MA_TIMER_RUNG_MEMORY);
}

static unsigned count_state(const ma_timer_core_t *t, int state)
{
    unsigned n = 0;
    for (int i = 0; i < MA_TIMER_TRACKED; i++) {
        if (t->slot[i].used && t->slot[i].state == state) {
            n++;
        }
    }
    return n;
}

static unsigned ringing_count(const ma_timer_core_t *t)
{
    return count_state(t, S_RINGING) + t->generic_ringing;
}

static unsigned due_count(const ma_timer_core_t *t)
{
    return count_state(t, S_DUE) + t->generic_due;
}

/* A ring (or an unstarted request) with nothing left to ring ends with a RING_STOP. */
static void ring_settle(ma_timer_core_t *t)
{
    if (t->ring_phase != P_IDLE && ringing_count(t) == 0 && due_count(t) == 0) {
        push(t, MA_TIMER_ACT_RING_STOP, t->ring_id);
        t->ring_phase = P_IDLE;
    }
}

static void remove_slot(ma_timer_core_t *t, int i, bool rang)
{
    if (rang) {
        rung_remember(t, t->slot[i].id);
    }
    memset(&t->slot[i], 0, sizeof t->slot[i]);
}

static void end_ring(ma_timer_core_t *t)
{
    for (int i = 0; i < MA_TIMER_TRACKED; i++) {
        if (t->slot[i].used && t->slot[i].state == S_RINGING) {
            remove_slot(t, i, true);
        }
    }
    t->generic_ringing = 0;
    push(t, MA_TIMER_ACT_RING_STOP, t->ring_id);
    t->ring_phase = P_IDLE;
}

/* time-driven transitions; called by tick and after every event */
static void advance(ma_timer_core_t *t, uint32_t now_ms)
{
    for (int i = 0; i < MA_TIMER_TRACKED; i++) {
        ma_timer_slot_t *s = &t->slot[i];
        if (s->used && s->state == S_RUNNING && !s->paused && (int32_t)(now_ms - s->end_ms) >= 0) {
            if (t->ring_phase == P_ACTIVE) {
                s->state = S_RINGING; /* joins the ring that is already sounding */
                push(t, MA_TIMER_ACT_CHANGED, 0);
            } else {
                s->state = S_DUE;
            }
        }
    }
    if (t->ring_phase == P_IDLE && due_count(t) > 0) {
        t->ring_id = t->next_ring_id++;
        t->ring_phase = P_REQUESTED;
        push(t, MA_TIMER_ACT_RING_REQUEST, t->ring_id);
    }
    if (t->ring_phase == P_ACTIVE && (uint32_t)(now_ms - t->ring_started_ms) >= MA_TIMER_RING_MAX_MS) {
        end_ring(t);
    }
}

void ma_timer_core_init(ma_timer_core_t *t)
{
    memset(t, 0, sizeof *t);
    t->next_ring_id = 1;
}

/* the ranking key: ms left, relative to now (a paused timer keeps its frozen remainder) */
static int64_t key_of(const ma_timer_slot_t *s, uint32_t now_ms)
{
    return s->paused ? (int64_t)s->frozen_ms : (int64_t)(int32_t)(s->end_ms - now_ms);
}

static void on_started(ma_timer_core_t *t, const ma_timer_evt_t *e, uint32_t now_ms)
{
    if (e->id[0] == '\0' || e->total_seconds == 0) {
        t->counters.ignored_invalid++;
        return;
    }
    const uint32_t total = e->total_seconds > MA_TIMER_MAX_SECONDS ? MA_TIMER_MAX_SECONDS : e->total_seconds;
    int idx = find(t, e->id);
    if (idx < 0) {
        for (int i = 0; i < MA_TIMER_TRACKED; i++) {
            if (!t->slot[i].used) {
                idx = i;
                break;
            }
        }
    }
    if (idx < 0) {
        /* full: evict the latest-ending running timer only if the newcomer ends strictly sooner */
        const int64_t new_key = (int64_t)total * 1000;
        int worst = -1;
        for (int i = 0; i < MA_TIMER_TRACKED; i++) {
            const ma_timer_slot_t *s = &t->slot[i];
            if (s->state != S_RUNNING) {
                continue;
            }
            if (worst < 0 || key_of(s, now_ms) > key_of(&t->slot[worst], now_ms) ||
                (key_of(s, now_ms) == key_of(&t->slot[worst], now_ms) && s->seq > t->slot[worst].seq)) {
                worst = i;
            }
        }
        if (worst < 0 || new_key >= key_of(&t->slot[worst], now_ms)) {
            t->counters.untracked++;
            return;
        }
        t->counters.untracked++;
        memset(&t->slot[worst], 0, sizeof t->slot[worst]);
        idx = worst;
    }
    ma_timer_slot_t *s = &t->slot[idx];
    memset(s, 0, sizeof *s);
    s->used = true;
    s->state = S_RUNNING;
    s->seq = t->next_seq++;
    copy_str(s->id, sizeof s->id, e->id);
    copy_str(s->name, sizeof s->name, e->name);
    s->end_ms = now_ms + total * 1000u;
    rung_forget(t, e->id);
    push(t, MA_TIMER_ACT_CHANGED, 0);
    ring_settle(t); /* a replaced due or ringing timer may leave nothing to ring */
}

static void on_updated(ma_timer_core_t *t, const ma_timer_evt_t *e, uint32_t now_ms)
{
    const int i = find(t, e->id);
    if (i < 0) {
        t->counters.ignored_unknown++;
        return;
    }
    if (e->total_seconds == 0) {
        t->counters.ignored_invalid++;
        return;
    }
    ma_timer_slot_t *s = &t->slot[i];
    if (s->state != S_RUNNING) {
        return; /* a timer that already went due is not paused or resumed */
    }
    const uint32_t total = e->total_seconds > MA_TIMER_MAX_SECONDS ? MA_TIMER_MAX_SECONDS : e->total_seconds;
    if (e->is_active) {
        s->paused = false;
        s->end_ms = now_ms + total * 1000u;
    } else {
        s->paused = true;
        s->frozen_ms = total * 1000u;
    }
    push(t, MA_TIMER_ACT_CHANGED, 0);
}

static void on_cancelled(ma_timer_core_t *t, const ma_timer_evt_t *e)
{
    const int i = find(t, e->id);
    if (i < 0) {
        t->counters.ignored_unknown++;
        return;
    }
    remove_slot(t, i, false);
    push(t, MA_TIMER_ACT_CHANGED, 0);
    ring_settle(t);
}

static void on_finished(ma_timer_core_t *t, const ma_timer_evt_t *e, uint32_t now_ms)
{
    const int i = find(t, e->id);
    if (i >= 0) {
        ma_timer_slot_t *s = &t->slot[i];
        if (s->state != S_RUNNING) {
            t->counters.dedup_finished++;
            return;
        }
        s->paused = false;
        s->end_ms = now_ms; /* due now; advance() turns it into DUE */
        return;
    }
    if (rung_has(t, e->id)) {
        t->counters.dedup_finished++;
        return;
    }
    /* untracked (never tracked, or evicted): a generic ring, joining an active one */
    rung_remember(t, e->id);
    if (t->ring_phase == P_ACTIVE) {
        if (t->generic_ringing < 255) {
            t->generic_ringing++;
        }
        push(t, MA_TIMER_ACT_CHANGED, 0);
    } else if (t->generic_due < 255) {
        t->generic_due++;
    }
}

void ma_timer_core_event(ma_timer_core_t *t, const ma_timer_evt_t *e, uint32_t now_ms)
{
    switch (e->kind) {
    case MA_TIMER_EVT_STARTED:
        on_started(t, e, now_ms);
        break;
    case MA_TIMER_EVT_UPDATED:
        on_updated(t, e, now_ms);
        break;
    case MA_TIMER_EVT_CANCELLED:
        on_cancelled(t, e);
        break;
    case MA_TIMER_EVT_FINISHED:
        on_finished(t, e, now_ms);
        break;
    }
    advance(t, now_ms);
}

void ma_timer_core_tick(ma_timer_core_t *t, uint32_t now_ms)
{
    advance(t, now_ms);
}

void ma_timer_core_ring_started(ma_timer_core_t *t, uint32_t ring_id, uint32_t now_ms)
{
    if (t->ring_phase != P_REQUESTED || ring_id != t->ring_id) {
        return;
    }
    t->ring_phase = P_ACTIVE;
    t->ring_started_ms = now_ms;
    for (int i = 0; i < MA_TIMER_TRACKED; i++) {
        if (t->slot[i].used && t->slot[i].state == S_DUE) {
            t->slot[i].state = S_RINGING;
        }
    }
    t->generic_ringing = (uint8_t)(t->generic_ringing + t->generic_due > 255 ? 255 : t->generic_ringing + t->generic_due);
    t->generic_due = 0;
    push(t, MA_TIMER_ACT_CHANGED, 0);
}

void ma_timer_core_stop_ringing(ma_timer_core_t *t, uint32_t now_ms)
{
    (void)now_ms;
    if (t->ring_phase == P_ACTIVE) {
        end_ring(t);
        push(t, MA_TIMER_ACT_CHANGED, 0);
    }
}

size_t ma_timer_core_take_actions(ma_timer_core_t *t, ma_timer_act_t *out, size_t cap)
{
    size_t n = t->q_n < cap ? t->q_n : cap;
    for (size_t i = 0; i < n; i++) {
        out[i] = t->q[i];
    }
    for (size_t i = n; i < t->q_n; i++) {
        t->q[i - n] = t->q[i];
    }
    t->q_n = (uint8_t)(t->q_n - n);
    return n;
}

void ma_timer_core_view(const ma_timer_core_t *t, uint32_t now_ms, ma_timer_view_t *out)
{
    int order[MA_TIMER_TRACKED];
    int n = 0;
    memset(out, 0, sizeof *out);
    for (int i = 0; i < MA_TIMER_TRACKED; i++) {
        const ma_timer_slot_t *s = &t->slot[i];
        if (!s->used || s->state == S_RINGING) {
            continue;
        }
        int pos = n++;
        while (pos > 0) {
            const ma_timer_slot_t *p = &t->slot[order[pos - 1]];
            const int64_t kp = key_of(p, now_ms);
            const int64_t ks = key_of(s, now_ms);
            if (kp < ks || (kp == ks && p->seq < s->seq)) {
                break;
            }
            order[pos] = order[pos - 1];
            pos--;
        }
        order[pos] = i;
    }
    for (int k = 0; k < n; k++) {
        const ma_timer_slot_t *s = &t->slot[order[k]];
        const int64_t rem = key_of(s, now_ms);
        copy_str(out->e[k].name, sizeof out->e[k].name, s->name);
        out->e[k].remaining_s = rem > 0 && s->state == S_RUNNING ? (uint32_t)((rem + 999) / 1000) : 0;
        out->e[k].paused = s->paused;
        out->e[k].due = s->state == S_DUE;
    }
    out->n = (uint8_t)n;
    const ma_timer_slot_t *first = NULL;
    unsigned ringing = t->generic_ringing;
    for (int i = 0; i < MA_TIMER_TRACKED; i++) {
        const ma_timer_slot_t *s = &t->slot[i];
        if (s->used && s->state == S_RINGING) {
            ringing++;
            if (first == NULL || s->seq < first->seq) {
                first = s;
            }
        }
    }
    out->ringing = (uint8_t)(ringing > 255 ? 255 : ringing);
    out->ring_generic = t->generic_ringing > 0;
    if (first != NULL) {
        copy_str(out->ring_name, sizeof out->ring_name, first->name);
    }
}

const ma_timer_counters_t *ma_timer_core_counters(const ma_timer_core_t *t)
{
    return &t->counters;
}
