/*
 * ma_timer_core: the device's timer truth (HA-04, D-05..D-08, RESEARCH Pattern 3), pure C, no IDF
 * header, no clock of its own, no allocation.
 *
 * HA's Wyoming timer events go in; a countdown view and ring requests come out, all on the
 * device's own clock. Every input carries now_ms (a free-running uint32 millisecond count,
 * wrap-safe). Call ma_timer_core_tick at least once a second. After EVERY core call drain the
 * action queue with ma_timer_core_take_actions and execute the actions in order.
 *
 * Tracking (D-06): at most MA_TIMER_TRACKED timers, the ones that end soonest. A newcomer that
 * ends strictly sooner than the latest tracked running timer evicts it; otherwise it stays
 * untracked. Ties never evict, and equal ends are ordered by start sequence. An untracked timer
 * rings, with generic copy (ring_generic), when HA's timer-finished for its id arrives.
 * total_seconds is clamped to MA_TIMER_MAX_SECONDS so end times stay wrap-safe.
 *
 * Ring protocol (D-07, D-08): a timer that reaches zero is DUE and the core emits one
 * RING_REQUEST <ring_id>. The caller (the arbiter) answers with ma_timer_core_ring_started when
 * the ring actually starts; until then the timer stays due with remaining 0 in the view, however
 * long a voice turn holds the ring. From ring_started the ring lasts MA_TIMER_RING_MAX_MS, then
 * RING_STOP and the ringing timers are removed. ma_timer_core_stop_ringing stops all at once.
 * Another timer that reaches zero while a ring is active joins it (no second request). RING_STOP
 * also withdraws a request that never started (its timers were cancelled or replaced); a
 * ring_started for a withdrawn or unknown ring_id is ignored.
 *
 * View: e[] holds the running and due timers, soonest first; ringing timers are not in e[] and
 * are counted in `ringing`. Formatting (m:ss, +N, names) belongs to the face model.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define MA_TIMER_TRACKED 3
#define MA_TIMER_RING_MAX_MS 300000u
#define MA_TIMER_MAX_SECONDS 2000000u /* about 23 days; larger totals are clamped */
#define MA_TIMER_ID_MAX 64            /* with the NUL; longer ids are cut */
#define MA_TIMER_NAME_MAX 48          /* with the NUL; longer names are cut */
#define MA_TIMER_ACTIONS_MAX 8
#define MA_TIMER_RUNG_MEMORY 4        /* ids of timers that already rang, to dedupe a late HA finish */

typedef enum {
    MA_TIMER_EVT_STARTED = 0,
    MA_TIMER_EVT_UPDATED,
    MA_TIMER_EVT_CANCELLED,
    MA_TIMER_EVT_FINISHED,
} ma_timer_evt_kind_t;

typedef struct {
    ma_timer_evt_kind_t kind;
    char id[MA_TIMER_ID_MAX];
    char name[MA_TIMER_NAME_MAX];
    uint32_t total_seconds; /* STARTED: the duration. UPDATED: the seconds left (RESEARCH A10) */
    bool is_active;         /* UPDATED only */
} ma_timer_evt_t;

typedef enum {
    MA_TIMER_ACT_RING_REQUEST = 0, /* ring_id: ask the arbiter to start the ring */
    MA_TIMER_ACT_RING_STOP,        /* ring_id: stop the ring, or withdraw an unstarted request */
    MA_TIMER_ACT_CHANGED,          /* the view changed beyond the per-second countdown */
} ma_timer_act_kind_t;

typedef struct {
    ma_timer_act_kind_t kind;
    uint32_t ring_id;
} ma_timer_act_t;

typedef struct {
    char name[MA_TIMER_NAME_MAX]; /* empty: the face shows its unnamed copy */
    uint32_t remaining_s;         /* rounded up; 0 when due */
    bool paused;
    bool due;                     /* reached zero, ring not started yet (D-08) */
} ma_timer_view_entry_t;

typedef struct {
    ma_timer_view_entry_t e[MA_TIMER_TRACKED];
    uint8_t n;
    uint8_t ringing;                     /* ringing timers, tracked and generic */
    bool ring_generic;                   /* an untracked timer is part of the ring */
    char ring_name[MA_TIMER_NAME_MAX];   /* first ringing tracked timer, empty when none or unnamed */
} ma_timer_view_t;

typedef struct {
    uint32_t untracked;        /* timers not tracked or evicted */
    uint32_t ignored_unknown;  /* updated or cancelled for an unknown id */
    uint32_t ignored_invalid;  /* total_seconds 0 or empty id */
    uint32_t dedup_finished;   /* HA finished for a timer that already went due or rang */
    uint32_t actions_dropped;  /* action queue overflow (a caller bug) */
} ma_timer_counters_t;

typedef struct {
    bool used;
    uint8_t state;   /* 0 running, 1 due, 2 ringing */
    bool paused;
    char id[MA_TIMER_ID_MAX];
    char name[MA_TIMER_NAME_MAX];
    uint32_t seq;
    uint32_t end_ms;
    uint32_t frozen_ms;
} ma_timer_slot_t;

typedef struct {
    ma_timer_slot_t slot[MA_TIMER_TRACKED];
    uint32_t next_seq;
    uint8_t ring_phase; /* 0 idle, 1 requested, 2 active */
    uint32_t ring_id;
    uint32_t next_ring_id;
    uint32_t ring_started_ms;
    uint8_t generic_due;
    uint8_t generic_ringing;
    char rung[MA_TIMER_RUNG_MEMORY][MA_TIMER_ID_MAX];
    uint8_t rung_next;
    ma_timer_act_t q[MA_TIMER_ACTIONS_MAX];
    uint8_t q_n;
    ma_timer_counters_t counters;
} ma_timer_core_t;

void ma_timer_core_init(ma_timer_core_t *t);
void ma_timer_core_event(ma_timer_core_t *t, const ma_timer_evt_t *e, uint32_t now_ms);
void ma_timer_core_tick(ma_timer_core_t *t, uint32_t now_ms);
void ma_timer_core_ring_started(ma_timer_core_t *t, uint32_t ring_id, uint32_t now_ms);
void ma_timer_core_stop_ringing(ma_timer_core_t *t, uint32_t now_ms);
size_t ma_timer_core_take_actions(ma_timer_core_t *t, ma_timer_act_t *out, size_t cap);
void ma_timer_core_view(const ma_timer_core_t *t, uint32_t now_ms, ma_timer_view_t *out);
const ma_timer_counters_t *ma_timer_core_counters(const ma_timer_core_t *t);

#ifdef __cplusplus
}
#endif
