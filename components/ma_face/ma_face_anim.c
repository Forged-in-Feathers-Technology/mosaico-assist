/*
 * ma_face_anim: the eye pair and its per-state motion (UI-SPEC "Face States, Animation and
 * Motion"). LVGL task only. LVGL primitives only: lv_obj capsules and lv_line brows, lv_anim on
 * height, y and x. No image, no canvas, no transform rotation.
 *
 * Model: a shape (both heights, centre y, x shift, colour) is morphed from the previous state to
 * the new one by ONE anim; on top of it sit small additive offsets, each owned by one animation
 * (pulse height, anti-phase height for thinking-agent, blink lid, gaze / sweep / wobble x, bounce y). Entering a state bakes the offsets
 * into the "from" shape and deletes every loop, so at most 6 animations run: morph, one loop,
 * and in idle a blink and a gaze drift (the caption and icon fades in ma_face.c are the rest).
 */
#include <stddef.h>

#include "ma_face_internal.h"

#define EYE_H 120
#define EYE_RADIUS 48
#define CLOSED_H 8
#define CENTRE_Y 176
#define BROW_Y 68
#define RING_EYE_H 136
/* The ring view's eyes (MA_FACE_RINGING): 96 x 136 #F2F6F8, a wobble burst of 3 cycles in 1,050 ms, repeating
 * every 1,500 ms in step with the tone. One cycle is 350 ms: never above 3 Hz (out of contract under 334 ms). */
#define MA_FACE_RING_CYCLE_MS 1500
#define MA_FACE_RING_BURST_MS 1050
#define MA_FACE_RING_WOBBLE_PX 12

typedef struct {
    int32_t hl, hr, yc, dx;
    lv_color_t color;
} shape_t;

static lv_obj_t *s_eye[2];
static lv_obj_t *s_brow[2];
static bool s_brows_shown;
static shape_t s_from, s_to, s_cur;
static lv_color_t s_drawn_color;
static bool s_drawn_color_valid;
static int32_t s_pulse;       /* added to both heights */
static int32_t s_pulse_anti;  /* thinking-agent: added to the left height, taken from the right */
static int32_t s_lid;         /* 0 open .. 100 closed */
static int32_t s_dx_gaze, s_dx_sweep, s_dx_wobble;
static int32_t s_dy;          /* bounce, negative is up */
static int32_t s_dy_look;     /* the presence glance, 0 .. -16 */
static bool s_idle;
static uint32_t s_next_blink_ms, s_next_gaze_ms;
static bool s_second_blink_due;
static bool s_held;           /* Homie owns the band: the eyes are hidden and do not move */
static bool s_paused;         /* OFF or Dot-only: nothing moves until the stage returns */
static ma_face_state_t s_want_state = MA_FACE_IDLE; /* the newest state asked for, entered or not */
static uint32_t s_force_morph_ms; /* one-shot override of the next morph duration */
static ma_face_state_t s_last_state = MA_FACE_IDLE; /* the last state entered, ring or not */
static uint32_t s_rng = 0x2545F491u;

/* brows: left slants up towards the centre, right is flat (error only) */
static const lv_point_precise_t k_brow_left[2] = {{4, 24}, {84, 8}};
static const lv_point_precise_t k_brow_right[2] = {{4, 16}, {84, 16}};

static uint32_t rnd(uint32_t span)
{
    s_rng ^= s_rng << 13; /* xorshift32: deterministic, no hardware RNG needed */
    s_rng ^= s_rng >> 17;
    s_rng ^= s_rng << 5;
    return span ? s_rng % span : 0;
}

static int32_t lerp(int32_t a, int32_t b, int32_t t)
{
    return a + (b - a) * t / 255;
}

static void render(void)
{
    const int32_t dx = s_cur.dx + s_dx_gaze + s_dx_sweep + s_dx_wobble;
    const int32_t yc = s_cur.yc + s_dy + s_dy_look;
    const int32_t base_x[2] = {MA_FACE_EYE_X_LEFT, MA_FACE_EYE_X_RIGHT};
    const int32_t heights[2] = {s_cur.hl + s_pulse + s_pulse_anti, s_cur.hr + s_pulse - s_pulse_anti};
    for (int i = 0; i < 2; i++) {
        int32_t h = heights[i];
        if (s_lid > 0 && h > CLOSED_H) {
            h = CLOSED_H + (h - CLOSED_H) * (100 - s_lid) / 100;
        }
        if (h < 2) {
            h = 2;
        }
        lv_obj_set_size(s_eye[i], MA_FACE_EYE_W, h);
        lv_obj_set_pos(s_eye[i], base_x[i] + dx, yc - h / 2);
        lv_obj_set_style_radius(s_eye[i], h / 2 < EYE_RADIUS ? h / 2 : EYE_RADIUS, 0);
        if (!s_drawn_color_valid || !lv_color_eq(s_drawn_color, s_cur.color)) {
            lv_obj_set_style_bg_color(s_eye[i], s_cur.color, 0);
        }
        if (s_brows_shown && s_brow[i] != NULL) {
            lv_obj_set_pos(s_brow[i], base_x[i] + dx, BROW_Y);
        }
    }
    s_drawn_color = s_cur.color;
    s_drawn_color_valid = true;
}

/* ---- animation callbacks (var is always &s_cur so lv_anim_delete can find them) ---- */

static void morph_exec(void *var, int32_t t)
{
    (void)var;
    s_cur.hl = lerp(s_from.hl, s_to.hl, t);
    s_cur.hr = lerp(s_from.hr, s_to.hr, t);
    s_cur.yc = lerp(s_from.yc, s_to.yc, t);
    s_cur.dx = lerp(s_from.dx, s_to.dx, t);
    s_cur.color = lv_color_mix(s_to.color, s_from.color, (uint8_t)t);
    render();
}

static void pulse_exec(void *var, int32_t v)
{
    (void)var;
    s_pulse = v;
    render();
}

static void anti_exec(void *var, int32_t v)
{
    (void)var;
    s_pulse_anti = v;
    render();
}

static void sweep_exec(void *var, int32_t v)
{
    (void)var;
    s_dx_sweep = v;
    render();
}

static void bounce_exec(void *var, int32_t v)
{
    (void)var;
    s_dy = v;
    render();
}

static void wobble_exec(void *var, int32_t angle)
{
    (void)var;
    /* 3 cycles of +/- 8 px over 240 ms: angle runs 0..1080 degrees and ends on a zero crossing */
    s_dx_wobble = (8 * (int32_t)lv_trigo_sin((int16_t)(angle % 360))) / 32768;
    render();
}

static void ring_wobble_exec(void *var, int32_t angle)
{
    (void)var;
    /* ring view: 3 cycles of +/- MA_FACE_RING_WOBBLE_PX over MA_FACE_RING_BURST_MS (about 2.9 Hz, under the
     * 3 Hz limit); the rest of the 1,500 ms cycle is the repeat delay, where the angle stays on a zero crossing */
    s_dx_wobble = (MA_FACE_RING_WOBBLE_PX * (int32_t)lv_trigo_sin((int16_t)(angle % 360))) / 32768;
    render();
}

static void look_exec(void *var, int32_t v)
{
    (void)var;
    s_dy_look = v;
    render();
}

static void look_back(lv_anim_t *a)
{
    (void)a;
    /* hold 1,500 ms at the top, then return over 400 ms ease-in-out */
    lv_anim_t b;
    lv_anim_init(&b);
    lv_anim_set_var(&b, &s_cur);
    lv_anim_set_exec_cb(&b, look_exec);
    lv_anim_set_values(&b, -16, 0);
    lv_anim_set_delay(&b, 1500);
    lv_anim_set_duration(&b, 400);
    lv_anim_set_path_cb(&b, lv_anim_path_ease_in_out);
    lv_anim_start(&b);
}

static void blink_exec(void *var, int32_t v)
{
    (void)var;
    s_lid = v;
    render();
}

static void gaze_exec(void *var, int32_t v)
{
    (void)var;
    s_dx_gaze = v;
    render();
}

static void blink_done(lv_anim_t *a)
{
    (void)a;
    s_lid = 0;
    render();
    uint32_t now = lv_tick_get();
    if (s_second_blink_due) {
        s_second_blink_due = false;
        s_next_blink_ms = now + 120; /* the second blink of a double */
    } else {
        s_next_blink_ms = now + 3000 + rnd(3001);
    }
}

static void gaze_done(lv_anim_t *a)
{
    (void)a;
    s_dx_gaze = 0;
    render();
    s_next_gaze_ms = lv_tick_get() + 8000 + rnd(4001);
}

static void anim_basic(lv_anim_t *a, lv_anim_exec_xcb_t cb, int32_t from, int32_t to,
                       uint32_t duration, lv_anim_path_cb_t path)
{
    lv_anim_init(a);
    lv_anim_set_var(a, &s_cur);
    lv_anim_set_exec_cb(a, cb);
    lv_anim_set_values(a, from, to);
    lv_anim_set_duration(a, duration);
    lv_anim_set_path_cb(a, path);
}

static void stop_all(void)
{
    lv_anim_delete(&s_cur, morph_exec);
    lv_anim_delete(&s_cur, pulse_exec);
    lv_anim_delete(&s_cur, anti_exec);
    lv_anim_delete(&s_cur, sweep_exec);
    lv_anim_delete(&s_cur, bounce_exec);
    lv_anim_delete(&s_cur, wobble_exec);
    lv_anim_delete(&s_cur, ring_wobble_exec);
    lv_anim_delete(&s_cur, look_exec);
    lv_anim_delete(&s_cur, blink_exec);
    lv_anim_delete(&s_cur, gaze_exec);
}

static void sweep_loop(lv_anim_t *a)
{
    (void)a;
    lv_anim_t b;
    anim_basic(&b, sweep_exec, -24, 24, 800, lv_anim_path_ease_in_out);
    lv_anim_set_reverse_duration(&b, 800);
    lv_anim_set_repeat_count(&b, LV_ANIM_REPEAT_INFINITE);
    lv_anim_start(&b);
}

/* thinking-agent: left 96 -> 112 while the right goes 96 -> 80, then they swap; period 1,400 ms.
 * Runs between +16 and -16 once the first half-swing has left the equal heights. */
static void anti_loop(lv_anim_t *a)
{
    (void)a;
    lv_anim_t b;
    anim_basic(&b, anti_exec, 16, -16, 700, lv_anim_path_ease_in_out);
    lv_anim_set_reverse_duration(&b, 700);
    lv_anim_set_repeat_count(&b, LV_ANIM_REPEAT_INFINITE);
    lv_anim_start(&b);
}

static void show_brows(bool shown)
{
    s_brows_shown = shown;
    for (int i = 0; i < 2; i++) {
        if (s_brow[i] == NULL) {
            continue;
        }
        if (shown) {
            lv_obj_remove_flag(s_brow[i], LV_OBJ_FLAG_HIDDEN);
        } else {
            lv_obj_add_flag(s_brow[i], LV_OBJ_FLAG_HIDDEN);
        }
    }
}

static lv_obj_t *make_brow(lv_obj_t *screen, const lv_point_precise_t *pts, int32_t x)
{
    lv_obj_t *b = lv_line_create(screen);
    if (b == NULL) {
        return NULL;
    }
    lv_obj_remove_flag(b, LV_OBJ_FLAG_CLICKABLE | LV_OBJ_FLAG_SCROLLABLE);
    lv_line_set_points(b, pts, 2);
    lv_obj_set_style_line_width(b, 8, 0);
    lv_obj_set_style_line_color(b, lv_color_hex(0xFF6B6B), 0);
    lv_obj_set_style_line_rounded(b, true, 0);
    lv_obj_set_pos(b, x, BROW_Y);
    lv_obj_add_flag(b, LV_OBJ_FLAG_HIDDEN);
    return b;
}

bool ma_face_anim_build(lv_obj_t *screen, lv_obj_t *eye_left, lv_obj_t *eye_right)
{
    s_eye[0] = eye_left;
    s_eye[1] = eye_right;
    s_brow[0] = make_brow(screen, k_brow_left, MA_FACE_EYE_X_LEFT);
    s_brow[1] = make_brow(screen, k_brow_right, MA_FACE_EYE_X_RIGHT);
    s_cur = (shape_t){EYE_H, EYE_H, CENTRE_Y, 0, lv_color_hex(0x9DB4C0)};
    s_drawn_color = s_cur.color;
    s_drawn_color_valid = true;
    s_pulse = s_pulse_anti = s_lid = s_dx_gaze = s_dx_sweep = s_dx_wobble = s_dy = s_dy_look = 0;
    s_brows_shown = false;
    s_idle = false;
    return s_brow[0] != NULL && s_brow[1] != NULL;
}

static shape_t target(ma_face_state_t st, uint32_t *morph_ms)
{
    switch (st) {
    case MA_FACE_LISTENING:
        *morph_ms = 100;
        return (shape_t){EYE_H, EYE_H, CENTRE_Y, 0, lv_color_hex(0x4FC3F7)};
    case MA_FACE_THINKING:
        *morph_ms = 200;
        return (shape_t){88, 88, CENTRE_Y, 0, lv_color_hex(0xFFC857)};
    case MA_FACE_THINKING_AGENT:
        *morph_ms = 200;
        return (shape_t){96, 96, CENTRE_Y, 0, lv_color_hex(0xB69CFF)};
    case MA_FACE_SPEAKING:
        *morph_ms = 150;
        return (shape_t){EYE_H, EYE_H, CENTRE_Y, 0, lv_color_hex(0x7BE0A4)};
    case MA_FACE_MUTED:
        *morph_ms = 160;
        return (shape_t){CLOSED_H, CLOSED_H, CENTRE_Y, 0, lv_color_hex(0x5A6370)};
    case MA_FACE_ERROR:
        *morph_ms = 120;
        return (shape_t){EYE_H, 72, CENTRE_Y, 0, lv_color_hex(0xFF6B6B)};
    case MA_FACE_DISCONNECTED:
        *morph_ms = 300;
        return (shape_t){40, 40, CENTRE_Y + 16, 0, lv_color_hex(0x5A6370)};
    case MA_FACE_RINGING:
        *morph_ms = 150;
        return (shape_t){RING_EYE_H, RING_EYE_H, CENTRE_Y, 0, lv_color_hex(0xF2F6F8)};
    case MA_FACE_IDLE:
    default:
        *morph_ms = 200;
        return (shape_t){EYE_H, EYE_H, CENTRE_Y, 0, lv_color_hex(0x9DB4C0)};
    }
}

void ma_face_anim_enter(ma_face_state_t st, uint32_t now_ms)
{
    s_want_state = st;
    stop_all();
    if (s_held || s_paused) {
        s_idle = false; /* nothing runs on hidden eyes; ma_face_anim_hold(false) restarts the state */
        return;
    }

    /* bake the running offsets into the start shape so nothing jumps */
    s_from = s_cur;
    s_from.hl += s_pulse + s_pulse_anti;
    s_from.hr += s_pulse - s_pulse_anti;
    if (s_lid > 0) {
        s_from.hl = CLOSED_H + (s_from.hl - CLOSED_H) * (100 - s_lid) / 100;
        s_from.hr = CLOSED_H + (s_from.hr - CLOSED_H) * (100 - s_lid) / 100;
    }
    s_from.yc += s_dy + s_dy_look;
    s_from.dx += s_dx_gaze + s_dx_sweep + s_dx_wobble;
    s_pulse = s_pulse_anti = s_lid = s_dx_gaze = s_dx_sweep = s_dx_wobble = s_dy = s_dy_look = 0;
    s_second_blink_due = false;

    uint32_t morph_ms = 200;
    s_to = target(st, &morph_ms);
    if (s_last_state == MA_FACE_RINGING && st != MA_FACE_RINGING && s_force_morph_ms == 0) {
        s_force_morph_ms = 200; /* the ring view clears over 200 ms to the face */
    }
    s_last_state = st;
    if (s_force_morph_ms != 0) {
        morph_ms = s_force_morph_ms;
        s_force_morph_ms = 0;
    }
    s_cur = s_from;

    show_brows(st == MA_FACE_ERROR);
    s_idle = (st == MA_FACE_IDLE);

    lv_anim_t a;
    anim_basic(&a, morph_exec, 0, 255, morph_ms,
               st == MA_FACE_IDLE || st == MA_FACE_MUTED || st == MA_FACE_THINKING ||
                       st == MA_FACE_THINKING_AGENT || st == MA_FACE_DISCONNECTED
                   ? lv_anim_path_ease_out
                   : lv_anim_path_ease_in_out);
    lv_anim_start(&a);

    switch (st) {
    case MA_FACE_LISTENING:
        /* 120 <-> 136, period 1,000 ms, ease-in-out, until the state ends */
        anim_basic(&a, pulse_exec, 0, 16, 500, lv_anim_path_ease_in_out);
        lv_anim_set_reverse_duration(&a, 500);
        lv_anim_set_repeat_count(&a, LV_ANIM_REPEAT_INFINITE);
        lv_anim_start(&a);
        break;
    case MA_FACE_THINKING:
        /* look around: centre -> -24, then -24 <-> +24, period 1,600 ms */
        anim_basic(&a, sweep_exec, 0, -24, 400, lv_anim_path_ease_out);
        lv_anim_set_completed_cb(&a, sweep_loop);
        lv_anim_start(&a);
        break;
    case MA_FACE_THINKING_AGENT:
        /* anti-phase: centre -> +16 (left 112, right 80), then +16 <-> -16, period 1,400 ms; no sideways move */
        anim_basic(&a, anti_exec, 0, 16, 350, lv_anim_path_ease_out);
        lv_anim_set_completed_cb(&a, anti_loop);
        lv_anim_start(&a);
        break;
    case MA_FACE_SPEAKING:
        /* bounce y 0 <-> -12, period 420 ms, both eyes in phase, while the state lasts */
        anim_basic(&a, bounce_exec, 0, -12, 210, lv_anim_path_ease_in_out);
        lv_anim_set_reverse_duration(&a, 210);
        lv_anim_set_repeat_count(&a, LV_ANIM_REPEAT_INFINITE);
        lv_anim_start(&a);
        break;
    case MA_FACE_ERROR:
        /* one wobble, 3 cycles of +/- 8 px over 240 ms, after the morph, then hold */
        anim_basic(&a, wobble_exec, 0, 1080, 240, lv_anim_path_linear);
        lv_anim_set_delay(&a, morph_ms);
        lv_anim_start(&a);
        break;
    case MA_FACE_RINGING:
        /* 3 cycles over 1,050 ms, then 450 ms of rest, repeating every 1,500 ms in step with the tone; one
         * anim for the whole repeat (the rest is its repeat delay), started after the morph */
        anim_basic(&a, ring_wobble_exec, 0, 1080, MA_FACE_RING_BURST_MS, lv_anim_path_linear);
        lv_anim_set_delay(&a, morph_ms);
        lv_anim_set_repeat_delay(&a, MA_FACE_RING_CYCLE_MS - MA_FACE_RING_BURST_MS);
        lv_anim_set_repeat_count(&a, LV_ANIM_REPEAT_INFINITE);
        lv_anim_start(&a);
        break;
    case MA_FACE_DISCONNECTED:
        /* slow breathing 40 <-> 48, period 3,000 ms */
        anim_basic(&a, pulse_exec, 0, 8, 1500, lv_anim_path_ease_in_out);
        lv_anim_set_reverse_duration(&a, 1500);
        lv_anim_set_delay(&a, morph_ms);
        lv_anim_set_repeat_count(&a, LV_ANIM_REPEAT_INFINITE);
        lv_anim_start(&a);
        break;
    case MA_FACE_IDLE:
        s_next_blink_ms = now_ms + 3000 + rnd(3001);
        s_next_gaze_ms = now_ms + 8000 + rnd(4001);
        break;
    case MA_FACE_MUTED:
    default:
        break;
    }
}

void ma_face_anim_hold(bool hold, ma_face_state_t state, uint32_t now_ms)
{
    if (hold) {
        stop_all();
        s_idle = false;
        s_held = true;
        return;
    }
    if (!s_held) {
        return;
    }
    s_held = false;
    /* the eyes come back as closed pills at the idle position and open to the state's shape */
    s_cur = (shape_t){CLOSED_H, CLOSED_H, CENTRE_Y, 0, s_cur.color};
    s_pulse = s_pulse_anti = s_lid = s_dx_gaze = s_dx_sweep = s_dx_wobble = s_dy = s_dy_look = 0;
    s_force_morph_ms = 160;
    ma_face_anim_enter(state, now_ms);
}

bool ma_face_anim_look_up(void)
{
    if (s_held || s_paused || !s_idle || s_dy_look != 0 || lv_anim_get(&s_cur, look_exec) != NULL) {
        return false;
    }
    /* both eyes up 16 px over 200 ms ease-out; look_back holds and returns */
    lv_anim_t a;
    anim_basic(&a, look_exec, 0, -16, 200, lv_anim_path_ease_out);
    lv_anim_set_completed_cb(&a, look_back);
    lv_anim_start(&a);
    return true;
}

void ma_face_anim_pause(bool pause, uint32_t now_ms)
{
    if (pause == s_paused) {
        return;
    }
    if (pause) {
        stop_all();
        s_idle = false;
        s_dy_look = 0;
        s_paused = true;
        return;
    }
    s_paused = false;
    if (!s_held) {
        ma_face_anim_enter(s_want_state, now_ms); /* the eyes morph from where they stopped to the state now */
    }
}

static void start_blink(void)
{
    lv_anim_t a;
    /* close 90 ms ease-in, hold 40 ms, open 110 ms ease-out */
    anim_basic(&a, blink_exec, 0, 100, 90, lv_anim_path_ease_in);
    lv_anim_set_reverse_delay(&a, 40);
    lv_anim_set_reverse_duration(&a, 110);
    lv_anim_set_completed_cb(&a, blink_done);
    lv_anim_start(&a);
}

void ma_face_anim_blink_now(void)
{
    if (s_idle && lv_anim_get(&s_cur, blink_exec) == NULL) {
        s_second_blink_due = false;
        start_blink();
    }
}

void ma_face_anim_tick(uint32_t now_ms)
{
    if (!s_idle) {
        return;
    }
    if ((int32_t)(now_ms - s_next_blink_ms) >= 0 && lv_anim_get(&s_cur, blink_exec) == NULL) {
        s_second_blink_due = (rnd(5) == 0); /* one in five is a double blink */
        start_blink();
    }
    if ((int32_t)(now_ms - s_next_gaze_ms) >= 0 && lv_anim_get(&s_cur, gaze_exec) == NULL) {
        /* both eyes shift +/- 8 px over 400 ms, return after 1,200 ms */
        lv_anim_t a;
        int32_t dir = (rnd(2) == 0) ? -8 : 8;
        anim_basic(&a, gaze_exec, 0, dir, 400, lv_anim_path_ease_in_out);
        lv_anim_set_reverse_delay(&a, 1200);
        lv_anim_set_reverse_duration(&a, 400);
        lv_anim_set_completed_cb(&a, gaze_done);
        lv_anim_start(&a);
    }
}
