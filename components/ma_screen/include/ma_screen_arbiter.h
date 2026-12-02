/*
 * ma_screen_arbiter: who owns the screen and the speaker (UI-05, D-17, D-02, D-08), pure C, no
 * IDF header, no clock of its own, no allocation.
 *
 * Levels, highest first: voice turn > ringing timer > announcement or HA question > agent
 * screen > face. After every call exactly one level owns the screen (ma_arb_level). Every input
 * carries now_ms (a free-running uint32 millisecond count, wrap-safe). Call ma_arb_tick at
 * least every 250 ms. After EVERY call drain the action queue with ma_arb_take_actions and
 * execute the actions in order.
 *
 * Audio is never cut: a ring, announcement or question that arrives while a voice turn, a ring
 * or an announcement owns the speaker waits in a queue of MA_ARB_QUEUE_MAX (a fifth drops the
 * oldest, with a DROPPED action). When the owner ends the next item starts by level (ring before
 * announcement or question), first come first served within a level. Only a silent agent screen
 * is cut: any higher level hides it (HIDE_SCREEN preempted) and it never comes back.
 *
 * Who tells the arbiter what:
 *  - the hub calls ma_arb_voice(true, turn) when a turn starts and (false) when it ends, and
 *    ma_arb_turn_playback when that turn's answer audio starts and ends;
 *  - the hub calls ma_arb_enqueue for a ring (ring_id), an announcement or a question, and
 *    ma_arb_item_done when the item finished by itself (after it also executed a STOP_RINGING or
 *    STOP_ITEM action), ma_arb_item_cancel when HA withdrew it;
 *  - a QUESTION hands over to the voice level: while the question prompt plays the hub calls
 *    ma_arb_voice(true, turn) directly and the arbiter takes the question as done in the same
 *    step. The hub must NOT call ma_arb_item_done(QUESTION) first: that would let a waiting
 *    item start between the prompt and the turn;
 *  - the agent screen capability calls ma_arb_screen_request with the turn that asked for it
 *    (0 = no turn, for example web chat) and executes the actions.
 *
 * Screen ownership: a request owned by the running voice turn is HELD and shows when that turn's
 * playback starts (at voice end if it never played), and its time box starts when the playback
 * ends. Any other request is BUSY while a voice turn, ring, announcement or question owns the
 * screen, and is SHOWN at once otherwise (replacing a shown screen). A hidden screen (expired,
 * dismissed, preempted or replaced) is never shown again: every show needs a new request.
 *
 * Action order inside one call is the order to execute. SHOW_SCREEN carries screen_seq and the
 * box length; BOX_START (same seq) says the box starts now: the expiry is emitted by ma_arb_tick
 * as HIDE_SCREEN(expired), exactly once. The hub confirms nothing back: the arbiter's state is
 * the truth, so after a STOP_RINGING or STOP_ITEM the hub also calls ma_arb_item_done.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    MA_ARB_FACE = 0,
    MA_ARB_SCREEN,
    MA_ARB_ANNOUNCE,
    MA_ARB_RING,
    MA_ARB_VOICE,
} ma_arb_level_t;

typedef enum {
    MA_ARB_ITEM_RING = 0,
    MA_ARB_ITEM_ANNOUNCE,
    MA_ARB_ITEM_QUESTION,
} ma_arb_item_t;

#define MA_ARB_QUEUE_MAX 4

typedef enum {
    MA_ARB_SCREEN_SHOWN = 0,
    MA_ARB_SCREEN_HELD,
    MA_ARB_SCREEN_BUSY,
} ma_arb_verdict_t;

typedef enum {
    MA_ARB_IN_PRESS = 0, /* the AI button */
    MA_ARB_IN_TAP,
} ma_arb_input_t;

typedef enum {
    MA_ARB_HIDE_EXPIRED = 0,
    MA_ARB_HIDE_DISMISSED,
    MA_ARB_HIDE_PREEMPTED,
    MA_ARB_HIDE_REPLACED,
} ma_arb_hide_t;

typedef enum {
    MA_ARB_ACT_START_ITEM = 0, /* item, id: start the ring, announcement or question prompt */
    MA_ARB_ACT_STOP_ITEM,      /* item, id: stop that announcement or question prompt now */
    MA_ARB_ACT_DROPPED,        /* item, id: it fell out of the full queue; answer HA with nothing */
    MA_ARB_ACT_SHOW_SCREEN,    /* screen_seq, box_ms */
    MA_ARB_ACT_HIDE_SCREEN,    /* screen_seq, hide */
    MA_ARB_ACT_START_TURN,     /* begin a voice turn (a press on the face or an agent screen) */
    MA_ARB_ACT_PASS_TO_VOICE,  /* hand the press or tap to the voice core (it cancels or ignores) */
    MA_ARB_ACT_STOP_RINGING,   /* id = ring id: stop every ringing timer; never a turn */
    MA_ARB_ACT_BOX_START,      /* screen_seq, box_ms: the time box starts now */
} ma_arb_act_kind_t;

typedef struct {
    ma_arb_act_kind_t kind;
    ma_arb_item_t item;
    uint32_t id;
    uint32_t screen_seq;
    uint32_t box_ms;
    ma_arb_hide_t hide;
} ma_arb_act_t;

#define MA_ARB_ACTIONS_MAX 16

typedef struct {
    ma_arb_item_t item;
    uint32_t id;
} ma_arb_entry_t;

/* Caller-allocated (about 0.6 KB). Fields are private. */
typedef struct {
    bool voice;
    uint32_t turn;
    uint8_t playback; /* 0 none yet, 1 started, 2 done (of the running turn) */
    bool playing;     /* an item owns the speaker */
    ma_arb_entry_t cur;
    ma_arb_entry_t wait[MA_ARB_QUEUE_MAX];
    uint8_t wait_n;
    bool shown;
    uint32_t seq;      /* seq of the shown screen */
    uint32_t box_ms;   /* box of the shown screen */
    bool box_started;
    uint32_t deadline; /* now_ms at which the box ends */
    bool held;
    uint32_t held_seq;
    uint32_t held_box_ms;
    uint32_t seq_counter;
    ma_arb_act_t q[MA_ARB_ACTIONS_MAX];
    uint8_t q_n;
    uint32_t q_lost; /* actions that did not fit (a caller that never drains) */
} ma_arb_t;

void ma_arb_init(ma_arb_t *a);

void ma_arb_voice(ma_arb_t *a, bool active, uint32_t turn_id, uint32_t now_ms);
void ma_arb_turn_playback(ma_arb_t *a, uint32_t turn_id, bool started, uint32_t now_ms);

void ma_arb_enqueue(ma_arb_t *a, ma_arb_item_t item, uint32_t id, uint32_t now_ms);
void ma_arb_item_done(ma_arb_t *a, ma_arb_item_t item, uint32_t id, uint32_t now_ms);
void ma_arb_item_cancel(ma_arb_t *a, ma_arb_item_t item, uint32_t id, uint32_t now_ms);

/* seconds 0 = default 60 s, otherwise clamped to 10..300 s. *screen_seq (may be NULL) gets the
 * seq of the screen the request created (SHOWN or HELD); it is untouched for BUSY. */
ma_arb_verdict_t ma_arb_screen_request(ma_arb_t *a, uint32_t owner_turn, uint32_t seconds,
                                       uint32_t now_ms, uint32_t *screen_seq);

/* The hub needs the screen for something that outranks a silent agent screen but is not an item of the
 * arbiter (the camera consent prompt, plan 05-09): a shown agent screen is hidden as preempted (HIDE_SCREEN)
 * and, like every hidden screen, never comes back. Does nothing without a shown screen, and nothing while a
 * voice turn, ring or announcement owns the screen (a turn-owned request that is still held stays held). */
void ma_arb_screen_drop(ma_arb_t *a, uint32_t now_ms);

void ma_arb_input(ma_arb_t *a, ma_arb_input_t input, uint32_t now_ms);
void ma_arb_tick(ma_arb_t *a, uint32_t now_ms);

size_t ma_arb_take_actions(ma_arb_t *a, ma_arb_act_t *out, size_t cap);

/* Who owns the screen. While a voice turn plays the answer for the screen it asked for, the
 * level is MA_ARB_VOICE and ma_arb_screen_shown is true. */
ma_arb_level_t ma_arb_level(const ma_arb_t *a);
bool ma_arb_screen_shown(const ma_arb_t *a);

#ifdef __cplusplus
}
#endif
