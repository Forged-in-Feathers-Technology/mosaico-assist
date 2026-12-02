/* Screen arbiter (UI-05, D-17). Pure C, see include/ma_screen_arbiter.h for the contract. */
#include "ma_screen_arbiter.h"

#include <string.h>

#define BOX_DEFAULT_S 60u
#define BOX_MIN_S 10u
#define BOX_MAX_S 300u

static void push(ma_arb_t *a, const ma_arb_act_t *act)
{
    if (a->q_n >= MA_ARB_ACTIONS_MAX) {
        a->q_lost++;
        return;
    }
    a->q[a->q_n++] = *act;
}

static void act_item(ma_arb_t *a, ma_arb_act_kind_t kind, ma_arb_item_t item, uint32_t id)
{
    ma_arb_act_t x;
    memset(&x, 0, sizeof(x));
    x.kind = kind;
    x.item = item;
    x.id = id;
    push(a, &x);
}

static void act_plain(ma_arb_t *a, ma_arb_act_kind_t kind)
{
    ma_arb_act_t x;
    memset(&x, 0, sizeof(x));
    x.kind = kind;
    push(a, &x);
}

static void hide_shown(ma_arb_t *a, ma_arb_hide_t why)
{
    if (!a->shown) {
        return;
    }
    ma_arb_act_t x;
    memset(&x, 0, sizeof(x));
    x.kind = MA_ARB_ACT_HIDE_SCREEN;
    x.screen_seq = a->seq;
    x.hide = why;
    push(a, &x);
    a->shown = false;
    a->box_started = false;
}

static void box_start(ma_arb_t *a, uint32_t now_ms)
{
    ma_arb_act_t x;
    memset(&x, 0, sizeof(x));
    x.kind = MA_ARB_ACT_BOX_START;
    x.screen_seq = a->seq;
    x.box_ms = a->box_ms;
    push(a, &x);
    a->box_started = true;
    a->deadline = now_ms + a->box_ms;
}

/* Show a new screen; with start_box false its box starts later, at the end of the playback. */
static void show(ma_arb_t *a, uint32_t seq, uint32_t box_ms, bool start_box, uint32_t now_ms)
{
    a->shown = true;
    a->seq = seq;
    a->box_ms = box_ms;
    a->box_started = false;
    ma_arb_act_t x;
    memset(&x, 0, sizeof(x));
    x.kind = MA_ARB_ACT_SHOW_SCREEN;
    x.screen_seq = seq;
    x.box_ms = box_ms;
    push(a, &x);
    if (start_box) {
        box_start(a, now_ms);
    }
}

static uint32_t clamp_box_ms(uint32_t seconds)
{
    if (seconds == 0) {
        seconds = BOX_DEFAULT_S;
    } else if (seconds < BOX_MIN_S) {
        seconds = BOX_MIN_S;
    } else if (seconds > BOX_MAX_S) {
        seconds = BOX_MAX_S;
    }
    return seconds * 1000u;
}

static uint32_t next_seq(ma_arb_t *a)
{
    a->seq_counter++;
    if (a->seq_counter == 0) {
        a->seq_counter = 1;
    }
    return a->seq_counter;
}

/* The owner (voice turn or item) ended: pick the next item by level, then first come first
 * served, else let a held screen show or a shown screen start its box. */
static void start_next(ma_arb_t *a, uint32_t now_ms)
{
    if (a->voice || a->playing) {
        return;
    }
    if (a->wait_n > 0) {
        uint8_t pick = 0;
        for (uint8_t i = 0; i < a->wait_n; i++) {
            if (a->wait[i].item == MA_ARB_ITEM_RING) {
                pick = i;
                break;
            }
        }
        a->cur = a->wait[pick];
        for (uint8_t i = pick; i + 1 < a->wait_n; i++) {
            a->wait[i] = a->wait[i + 1];
        }
        a->wait_n--;
        a->playing = true;
        a->held = false; /* a screen that never showed is gone, not queued */
        hide_shown(a, MA_ARB_HIDE_PREEMPTED);
        act_item(a, MA_ARB_ACT_START_ITEM, a->cur.item, a->cur.id);
        return;
    }
    if (a->held) {
        a->held = false;
        show(a, a->held_seq, a->held_box_ms, true, now_ms);
        return;
    }
    if (a->shown && !a->box_started) {
        box_start(a, now_ms);
    }
}

void ma_arb_init(ma_arb_t *a)
{
    memset(a, 0, sizeof(*a));
}

void ma_arb_voice(ma_arb_t *a, bool active, uint32_t turn_id, uint32_t now_ms)
{
    if (active) {
        if (a->voice && a->turn == turn_id) {
            return;
        }
        if (!a->voice && a->playing && a->cur.item == MA_ARB_ITEM_QUESTION) {
            a->playing = false; /* the question hands over to its turn, nothing starts between */
        }
        a->held = false;
        hide_shown(a, MA_ARB_HIDE_PREEMPTED);
        a->voice = true;
        a->turn = turn_id;
        a->playback = 0;
        return;
    }
    if (!a->voice) {
        return;
    }
    a->voice = false;
    a->playback = 0;
    start_next(a, now_ms);
}

void ma_arb_turn_playback(ma_arb_t *a, uint32_t turn_id, bool started, uint32_t now_ms)
{
    if (!a->voice || a->turn != turn_id) {
        return;
    }
    if (started) {
        if (a->playback >= 1) {
            return;
        }
        a->playback = 1;
        if (a->held) {
            a->held = false;
            show(a, a->held_seq, a->held_box_ms, false, now_ms);
        }
        return;
    }
    if (a->playback == 2) {
        return;
    }
    a->playback = 2;
    if (a->shown && !a->box_started) {
        box_start(a, now_ms);
    }
}

static bool same(const ma_arb_entry_t *e, ma_arb_item_t item, uint32_t id)
{
    return e->item == item && e->id == id;
}

static bool remove_waiting(ma_arb_t *a, ma_arb_item_t item, uint32_t id)
{
    for (uint8_t i = 0; i < a->wait_n; i++) {
        if (same(&a->wait[i], item, id)) {
            for (uint8_t j = i; j + 1 < a->wait_n; j++) {
                a->wait[j] = a->wait[j + 1];
            }
            a->wait_n--;
            return true;
        }
    }
    return false;
}

void ma_arb_enqueue(ma_arb_t *a, ma_arb_item_t item, uint32_t id, uint32_t now_ms)
{
    (void)now_ms;
    if (a->playing && same(&a->cur, item, id)) {
        return;
    }
    for (uint8_t i = 0; i < a->wait_n; i++) {
        if (same(&a->wait[i], item, id)) {
            return;
        }
    }
    if (!a->voice && !a->playing) {
        a->cur.item = item;
        a->cur.id = id;
        a->playing = true;
        hide_shown(a, MA_ARB_HIDE_PREEMPTED);
        act_item(a, MA_ARB_ACT_START_ITEM, item, id);
        return;
    }
    if (a->wait_n == MA_ARB_QUEUE_MAX) {
        act_item(a, MA_ARB_ACT_DROPPED, a->wait[0].item, a->wait[0].id);
        for (uint8_t j = 0; j + 1 < a->wait_n; j++) {
            a->wait[j] = a->wait[j + 1];
        }
        a->wait_n--;
    }
    a->wait[a->wait_n].item = item;
    a->wait[a->wait_n].id = id;
    a->wait_n++;
}

void ma_arb_item_done(ma_arb_t *a, ma_arb_item_t item, uint32_t id, uint32_t now_ms)
{
    if (a->playing && same(&a->cur, item, id)) {
        a->playing = false;
        start_next(a, now_ms);
        return;
    }
    (void)remove_waiting(a, item, id);
}

void ma_arb_item_cancel(ma_arb_t *a, ma_arb_item_t item, uint32_t id, uint32_t now_ms)
{
    if (a->playing && same(&a->cur, item, id)) {
        a->playing = false;
        act_item(a, MA_ARB_ACT_STOP_ITEM, item, id);
        start_next(a, now_ms);
        return;
    }
    (void)remove_waiting(a, item, id);
}

ma_arb_verdict_t ma_arb_screen_request(ma_arb_t *a, uint32_t owner_turn, uint32_t seconds,
                                       uint32_t now_ms, uint32_t *screen_seq)
{
    const uint32_t box_ms = clamp_box_ms(seconds);
    if (a->playing) {
        return MA_ARB_SCREEN_BUSY;
    }
    if (a->voice) {
        if (owner_turn == 0 || owner_turn != a->turn) {
            return MA_ARB_SCREEN_BUSY;
        }
        const uint32_t seq = next_seq(a);
        if (screen_seq != NULL) {
            *screen_seq = seq;
        }
        if (a->playback == 1) { /* the answer is already playing: show now, box at its end */
            hide_shown(a, MA_ARB_HIDE_REPLACED);
            a->held = false;
            show(a, seq, box_ms, false, now_ms);
            return MA_ARB_SCREEN_SHOWN;
        }
        hide_shown(a, MA_ARB_HIDE_REPLACED);
        a->held = true;
        a->held_seq = seq;
        a->held_box_ms = box_ms;
        return MA_ARB_SCREEN_HELD;
    }
    const uint32_t seq = next_seq(a);
    if (screen_seq != NULL) {
        *screen_seq = seq;
    }
    hide_shown(a, MA_ARB_HIDE_REPLACED);
    show(a, seq, box_ms, true, now_ms);
    return MA_ARB_SCREEN_SHOWN;
}

void ma_arb_screen_drop(ma_arb_t *a, uint32_t now_ms)
{
    (void)now_ms;
    if (a->voice || a->playing) {
        return;
    }
    hide_shown(a, MA_ARB_HIDE_PREEMPTED);
}

void ma_arb_input(ma_arb_t *a, ma_arb_input_t input, uint32_t now_ms)
{
    (void)now_ms;
    if (a->voice) {
        act_plain(a, MA_ARB_ACT_PASS_TO_VOICE);
        a->held = false;
        hide_shown(a, MA_ARB_HIDE_DISMISSED);
        return;
    }
    if (a->playing) {
        if (a->cur.item == MA_ARB_ITEM_RING) {
            act_item(a, MA_ARB_ACT_STOP_RINGING, a->cur.item, a->cur.id);
        } else {
            act_item(a, MA_ARB_ACT_STOP_ITEM, a->cur.item, a->cur.id);
        }
        return;
    }
    if (a->shown) {
        hide_shown(a, MA_ARB_HIDE_DISMISSED);
        if (input == MA_ARB_IN_PRESS) {
            act_plain(a, MA_ARB_ACT_START_TURN);
        }
        return;
    }
    act_plain(a, input == MA_ARB_IN_PRESS ? MA_ARB_ACT_START_TURN : MA_ARB_ACT_PASS_TO_VOICE);
}

void ma_arb_tick(ma_arb_t *a, uint32_t now_ms)
{
    if (a->shown && a->box_started && (int32_t)(now_ms - a->deadline) >= 0) {
        hide_shown(a, MA_ARB_HIDE_EXPIRED);
    }
}

size_t ma_arb_take_actions(ma_arb_t *a, ma_arb_act_t *out, size_t cap)
{
    size_t n = a->q_n < cap ? a->q_n : cap;
    for (size_t i = 0; i < n; i++) {
        out[i] = a->q[i];
    }
    for (size_t i = n; i < a->q_n; i++) {
        a->q[i - n] = a->q[i];
    }
    a->q_n = (uint8_t)(a->q_n - n);
    return n;
}

ma_arb_level_t ma_arb_level(const ma_arb_t *a)
{
    if (a->voice) {
        return MA_ARB_VOICE;
    }
    if (a->playing) {
        return a->cur.item == MA_ARB_ITEM_RING ? MA_ARB_RING : MA_ARB_ANNOUNCE;
    }
    return a->shown ? MA_ARB_SCREEN : MA_ARB_FACE;
}

bool ma_arb_screen_shown(const ma_arb_t *a)
{
    return a->shown;
}
