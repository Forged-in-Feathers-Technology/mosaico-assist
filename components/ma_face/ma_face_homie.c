/*
 * ma_face_homie: the on-device agent's face (UI-SPEC "Homie", D-09). Six LVGL objects built from the
 * shared pure geometry (ma_face_homie_geom, FULL): chimney, roof line, body, two eyes, mouth. Created
 * lazily on the first show and kept hidden afterwards; never deleted. LVGL task only.
 *
 * Model: one set of offsets (settle lift, speaking bounce, look-around x, eye height, mouth height) is
 * applied by one render(); each offset is owned by one lv_anim, so a state runs a loop (look-around or
 * bounce, plus the mouth in the same callback), the short settle on entry, or the idle blink. Fades are
 * not used: Homie shows and hides at once. The eyes of the face are hidden by the caller, not here.
 */
#include <stddef.h>

#include "ma_face_internal.h"

#define COLOR_BODY 0xB69CFF
#define COLOR_FEATURE 0x000000
#define EYE_BLINK_H 4
#define BOUNCE_PX 12
#define MOUTH_OPEN_EXTRA 8 /* the mouth height grows from 8 to 16 while speaking */
#define LOOK_PX 8
#define SETTLE_PX 16

static lv_obj_t *s_chimney;
static lv_obj_t *s_roof;
static lv_obj_t *s_body;
static lv_obj_t *s_eye[2];
static lv_obj_t *s_mouth;
static lv_obj_t *s_home;     /* the face screen: Homie goes back here before another screen is deleted */
static lv_obj_t *s_parent;
static lv_point_precise_t s_roof_pts[3]; /* lv_line keeps the pointer */
static ma_face_homie_geom_t s_g;
static bool s_built;
static bool s_visible;
static ma_face_homie_mode_t s_mode;
static int32_t s_bx, s_by;   /* box origin on the parent */
static int32_t s_lift;       /* settle: +16 .. 0 */
static int32_t s_bounce;     /* 0 .. 12 upwards */
static int32_t s_look;       /* eyes x offset, -8 .. +8 */
static int32_t s_eye_h;      /* 32 .. 4 (blink) */
static int32_t s_mouth_extra; /* 0 .. 8 */
static uint32_t s_next_blink_ms;
static uint32_t s_rng = 0x1F123BB5u;

static uint32_t rnd(uint32_t span)
{
    s_rng ^= s_rng << 13; /* xorshift32: deterministic, no hardware RNG needed */
    s_rng ^= s_rng >> 17;
    s_rng ^= s_rng << 5;
    return span ? s_rng % span : 0;
}

static int32_t min32(int32_t a, int32_t b)
{
    return a < b ? a : b;
}

/* Position and size every part from the geometry and the current offsets. */
static void render(void)
{
    if (!s_built) {
        return;
    }
    const int32_t oy = s_by + s_lift - s_bounce;
    lv_obj_set_pos(s_chimney, s_bx + s_g.chimney.x, oy + s_g.chimney.y);
    lv_obj_set_pos(s_roof, s_bx, oy);
    lv_obj_set_pos(s_body, s_bx + s_g.body.x, oy + s_g.body.y);

    const ma_face_hpart_t *eyes[2] = {&s_g.eye_l, &s_g.eye_r};
    for (int i = 0; i < 2; i++) {
        const int32_t centre = oy + eyes[i]->y + eyes[i]->h / 2;
        const int32_t h = s_eye_h;
        lv_obj_set_size(s_eye[i], eyes[i]->w, h);
        lv_obj_set_pos(s_eye[i], s_bx + eyes[i]->x + s_look, centre - h / 2);
        lv_obj_set_style_radius(s_eye[i], min32(eyes[i]->r, h / 2), 0);
    }
    const int32_t mh = s_g.mouth.h + s_mouth_extra;
    const int32_t mcentre = oy + s_g.mouth.y + s_g.mouth.h / 2;
    lv_obj_set_size(s_mouth, s_g.mouth.w, mh);
    lv_obj_set_pos(s_mouth, s_bx + s_g.mouth.x, mcentre - mh / 2);
    lv_obj_set_style_radius(s_mouth, min32(s_g.mouth.r, mh / 2), 0);
}

static lv_obj_t *make_part(lv_obj_t *parent, const ma_face_hpart_t *p, uint32_t rgb)
{
    lv_obj_t *o = lv_obj_create(parent);
    if (o == NULL) {
        return NULL;
    }
    lv_obj_remove_style_all(o);
    lv_obj_remove_flag(o, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_size(o, p->w, p->h);
    lv_obj_set_style_radius(o, p->r, 0);
    lv_obj_set_style_bg_color(o, lv_color_hex(rgb), 0);
    lv_obj_set_style_bg_opa(o, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(o, 0, 0);
    lv_obj_set_style_shadow_width(o, 0, 0);
    return o;
}

static void set_hidden(bool hidden)
{
    lv_obj_t *all[] = {s_chimney, s_roof, s_body, s_eye[0], s_eye[1], s_mouth};
    for (size_t i = 0; i < sizeof(all) / sizeof(all[0]); i++) {
        if (hidden) {
            lv_obj_add_flag(all[i], LV_OBJ_FLAG_HIDDEN);
        } else {
            lv_obj_remove_flag(all[i], LV_OBJ_FLAG_HIDDEN);
        }
    }
}

/* Build the six objects once, in drawing order: the roof covers the chimney's foot, the body the roof's
 * feet, the features sit on the body. */
static bool build(lv_obj_t *parent)
{
    ma_face_homie_geom(MA_FACE_HOMIE_GEOM_FULL, &s_g);
    s_chimney = make_part(parent, &s_g.chimney, COLOR_BODY);
    s_roof = lv_line_create(parent);
    if (s_roof != NULL) {
        for (int i = 0; i < 3; i++) {
            s_roof_pts[i].x = s_g.roof[i][0];
            s_roof_pts[i].y = s_g.roof[i][1];
        }
        lv_obj_remove_flag(s_roof, LV_OBJ_FLAG_CLICKABLE | LV_OBJ_FLAG_SCROLLABLE);
        lv_line_set_points(s_roof, s_roof_pts, 3);
        lv_obj_set_style_line_width(s_roof, s_g.roof_w, 0);
        lv_obj_set_style_line_color(s_roof, lv_color_hex(COLOR_BODY), 0);
        lv_obj_set_style_line_rounded(s_roof, true, 0);
    }
    s_body = make_part(parent, &s_g.body, COLOR_BODY);
    s_eye[0] = make_part(parent, &s_g.eye_l, COLOR_FEATURE);
    s_eye[1] = make_part(parent, &s_g.eye_r, COLOR_FEATURE);
    s_mouth = make_part(parent, &s_g.mouth, COLOR_FEATURE);
    if (s_chimney == NULL || s_roof == NULL || s_body == NULL || s_eye[0] == NULL ||
        s_eye[1] == NULL || s_mouth == NULL) {
        /* leave nothing half built: the parts that exist go with the parent screen */
        s_built = false;
        return false;
    }
    s_built = true;
    s_parent = parent;
    return true;
}

/* ---- animations (var is always &s_visible so lv_anim_delete can find them) ---- */

static void bounce_exec(void *var, int32_t v)
{
    (void)var;
    /* one animation drives the box and the mouth together, in phase (0..12 px, mouth 8..16) */
    s_bounce = v;
    s_mouth_extra = v * MOUTH_OPEN_EXTRA / BOUNCE_PX;
    render();
}

static void look_exec(void *var, int32_t v)
{
    (void)var;
    s_look = v;
    render();
}

static void settle_exec(void *var, int32_t v)
{
    (void)var;
    s_lift = v;
    render();
}

static void blink_exec(void *var, int32_t v)
{
    (void)var;
    s_eye_h = v;
    render();
}

static void blink_done(lv_anim_t *a)
{
    (void)a;
    s_eye_h = s_g.eye_l.h;
    render();
    s_next_blink_ms = lv_tick_get() + 3000 + rnd(3001);
}

static void stop_all(void)
{
    lv_anim_delete(&s_visible, bounce_exec);
    lv_anim_delete(&s_visible, look_exec);
    lv_anim_delete(&s_visible, settle_exec);
    lv_anim_delete(&s_visible, blink_exec);
}

static void anim_basic(lv_anim_t *a, lv_anim_exec_xcb_t cb, int32_t from, int32_t to,
                       uint32_t duration, lv_anim_path_cb_t path)
{
    lv_anim_init(a);
    lv_anim_set_var(a, &s_visible);
    lv_anim_set_exec_cb(a, cb);
    lv_anim_set_values(a, from, to);
    lv_anim_set_duration(a, duration);
    lv_anim_set_path_cb(a, path);
}

static void look_loop(lv_anim_t *a)
{
    (void)a;
    /* -8 <-> +8, period 1,600 ms, ease-in-out */
    lv_anim_t b;
    anim_basic(&b, look_exec, -LOOK_PX, LOOK_PX, 800, lv_anim_path_ease_in_out);
    lv_anim_set_reverse_duration(&b, 800);
    lv_anim_set_repeat_count(&b, LV_ANIM_REPEAT_INFINITE);
    lv_anim_start(&b);
}

static void start_blink(void)
{
    lv_anim_t a;
    /* eyes 32 -> 4 in 90 ms, hold 40 ms, 4 -> 32 in 110 ms */
    anim_basic(&a, blink_exec, s_g.eye_l.h, EYE_BLINK_H, 90, lv_anim_path_ease_in);
    lv_anim_set_reverse_delay(&a, 40);
    lv_anim_set_reverse_duration(&a, 110);
    lv_anim_set_completed_cb(&a, blink_done);
    lv_anim_start(&a);
}

/* Set the offsets for a mode and start its motion. `fresh` adds the 200 ms settle from y +16. */
static void enter_mode(ma_face_homie_mode_t mode, bool fresh)
{
    stop_all();
    s_mode = mode;
    s_bounce = 0;
    s_look = 0;
    s_eye_h = s_g.eye_l.h;
    s_mouth_extra = 0;
    s_lift = 0;
    lv_anim_t a;
    if (fresh && mode != MA_FACE_HOMIE_SCREEN) {
        s_lift = SETTLE_PX;
        anim_basic(&a, settle_exec, SETTLE_PX, 0, 200, lv_anim_path_ease_out);
        lv_anim_start(&a);
    }
    switch (mode) {
    case MA_FACE_HOMIE_THINKING:
        /* look around: centre -> -8 first, then -8 <-> +8 */
        anim_basic(&a, look_exec, 0, -LOOK_PX, 200, lv_anim_path_ease_out);
        lv_anim_set_completed_cb(&a, look_loop);
        lv_anim_start(&a);
        break;
    case MA_FACE_HOMIE_SPEAKING:
        /* box y 0 <-> -12, period 420 ms; the mouth 8 <-> 16 in phase from the same callback */
        anim_basic(&a, bounce_exec, 0, BOUNCE_PX, 210, lv_anim_path_ease_in_out);
        lv_anim_set_reverse_duration(&a, 210);
        lv_anim_set_repeat_count(&a, LV_ANIM_REPEAT_INFINITE);
        lv_anim_start(&a);
        break;
    case MA_FACE_HOMIE_IDLE_HOLD:
    case MA_FACE_HOMIE_SCREEN:
    default:
        s_next_blink_ms = lv_tick_get() + 3000 + rnd(3001);
        break;
    }
    render();
}

/* ---- public ---- */

bool ma_face_homie_show(lv_obj_t *parent, int32_t x, int32_t y, ma_face_homie_mode_t mode)
{
    if (parent == NULL) {
        return false;
    }
    if (!s_built && !build(parent)) {
        return false;
    }
    if (parent != s_parent) {
        lv_obj_t *all[] = {s_chimney, s_roof, s_body, s_eye[0], s_eye[1], s_mouth};
        for (size_t i = 0; i < sizeof(all) / sizeof(all[0]); i++) {
            lv_obj_set_parent(all[i], parent);
        }
        s_parent = parent;
    }
    const bool fresh = !s_visible;
    if (fresh || x != s_bx || y != s_by || mode != s_mode) {
        s_bx = x;
        s_by = y;
        enter_mode(mode, fresh);
    }
    if (fresh) {
        set_hidden(false);
        s_visible = true;
    }
    return true;
}

void ma_face_homie_hide(void)
{
    if (!s_built) {
        return;
    }
    stop_all();
    set_hidden(true);
    s_visible = false;
    if (s_home != NULL && s_parent != s_home) {
        /* back on the face screen, so deleting the agent screen does not delete Homie's parts */
        lv_obj_t *all[] = {s_chimney, s_roof, s_body, s_eye[0], s_eye[1], s_mouth};
        for (size_t i = 0; i < sizeof(all) / sizeof(all[0]); i++) {
            lv_obj_set_parent(all[i], s_home);
        }
        s_parent = s_home;
    }
}

bool ma_face_homie_visible(void)
{
    return s_built && s_visible;
}

void ma_face_homie_set_home(lv_obj_t *face_screen)
{
    s_home = face_screen;
}

void ma_face_homie_tick(uint32_t now_ms)
{
    if (!s_visible || (s_mode != MA_FACE_HOMIE_IDLE_HOLD && s_mode != MA_FACE_HOMIE_SCREEN)) {
        return;
    }
    if ((int32_t)(now_ms - s_next_blink_ms) >= 0 && lv_anim_get(&s_visible, blink_exec) == NULL) {
        start_blink();
    }
}
