/*
 * ma_face_overlay: the always-on parts of the face that sit on the display's top layer (UI-SPEC "Timers:
 * chip, card, ring" and "Presence on the device"): the timer chip (D-05, D-06), the timer card, the camera
 * dot (D-16, PRES-03) and the sleep-stage rendering (D-18). LVGL task only; ma_face.c calls in from its
 * 16 ms tick under the session lock. Every string and position comes from the tested model functions in
 * ma_face_model.c (ma_face_chip_text, ma_face_card_name, ma_face_fmt_clock, ma_face_dot_y), never composed
 * here. Fades go through bg_opa and text_opa only: no object opacity layer is allocated. The top layer
 * belongs to the display, not to a screen, so nothing that loads over the face covers these objects.
 * None of them is clickable: touches reach the face through the display_service observer, and an agent
 * screen's own widgets keep their input.
 */
#include <stdbool.h>
#include <string.h>

#include "esp_log.h"

#include "display_service.h"
#include "lvgl.h"
#include "ma_face_internal.h"
#include "ma_memprobe.h"

static const char *TAG = "ma_face_overlay";

#define CHIP_Y 24
#define CHIP_H 43
#define CHIP_MAX_W 336
#define CHIP_PAD_HOR 16
#define CHIP_EXT_CLICK 12
#define CHIP_FADE_MS 160
#define COLOR_CHIP_FILL 0x2A323A
#define COLOR_TEXT 0xF2F6F8
#define SCREEN_W 480

static lv_display_t *s_disp;
static bool s_built;

/* the snapshot and the moment it arrived: the countdown is recomputed from these once per second */
static ma_face_timers_t s_timers;
static uint32_t s_timers_t0;

/* ---- the chip ---- */

static lv_obj_t *s_chip;
static bool s_chip_want;      /* shown, or fading in */
static int32_t s_chip_opa;    /* 0..255, the fade position */
static int32_t s_chip_x, s_chip_w;
static char s_chip_text[64];

static void chip_opa_exec(void *var, int32_t o)
{
    (void)var;
    s_chip_opa = o;
    lv_obj_set_style_bg_opa(s_chip, (lv_opa_t)o, 0);
    lv_obj_set_style_text_opa(s_chip, (lv_opa_t)o, 0);
}

static void chip_fade_done(lv_anim_t *a)
{
    (void)a;
    if (s_chip_opa == 0) {
        lv_obj_add_flag(s_chip, LV_OBJ_FLAG_HIDDEN);
    }
}

static void chip_set_visible(bool visible)
{
    if (visible == s_chip_want) {
        return;
    }
    s_chip_want = visible;
    lv_anim_delete(&s_chip_opa, chip_opa_exec);
    if (visible) {
        lv_obj_remove_flag(s_chip, LV_OBJ_FLAG_HIDDEN);
    }
    lv_anim_t a;
    lv_anim_init(&a);
    lv_anim_set_var(&a, &s_chip_opa);
    lv_anim_set_exec_cb(&a, chip_opa_exec);
    lv_anim_set_values(&a, s_chip_opa, visible ? LV_OPA_COVER : LV_OPA_TRANSP);
    lv_anim_set_duration(&a, CHIP_FADE_MS);
    lv_anim_set_path_cb(&a, lv_anim_path_linear);
    lv_anim_set_completed_cb(&a, chip_fade_done);
    lv_anim_start(&a);
}

/* The snapshot as it stands `now`: whole seconds since it arrived are taken off the running timers. */
static void timers_view(uint32_t now_ms, ma_face_timers_t *out)
{
    *out = s_timers;
    const uint32_t elapsed = (now_ms - s_timers_t0) / 1000u;
    for (unsigned i = 0; i < out->n && i < 3; i++) {
        if (!out->e[i].due) {
            out->e[i].remaining_s = out->e[i].remaining_s > elapsed ? out->e[i].remaining_s - elapsed : 0;
        }
    }
}

static ma_face_stage_t s_stage = MA_FACE_STAGE_ACTIVE; /* the stage rendered so far */
static bool s_dark;                                      /* the face is covered or paused (OFF done, DOT_ONLY) */

/* No chip while the face is dark: Dot-only shows only the dot, and Off has the panel switched off. */
static bool chip_allowed(void)
{
    return s_stage != MA_FACE_STAGE_DOT_ONLY && !(s_stage == MA_FACE_STAGE_OFF && s_dark);
}

static void chip_refresh(uint32_t now_ms)
{
    ma_face_timers_t v;
    timers_view(now_ms, &v);
    char text[sizeof(s_chip_text)];
    (void)ma_face_chip_text(&v, text, sizeof(text));
    if (text[0] == '\0' || !chip_allowed()) {
        chip_set_visible(false); /* no placeholder: nothing is drawn without a timer */
        return;
    }
    if (strcmp(text, s_chip_text) != 0) {
        strlcpy(s_chip_text, text, sizeof(s_chip_text));
        lv_label_set_text(s_chip, s_chip_text);
        int32_t w = (int32_t)ma_face_text_px(24, s_chip_text) + 2 * CHIP_PAD_HOR + 4; /* 4 px slack: kerning */
        if (w > CHIP_MAX_W) {
            w = CHIP_MAX_W;
        }
        s_chip_w = w;
        s_chip_x = (SCREEN_W - w) / 2;
        lv_obj_set_size(s_chip, w, CHIP_H);
        lv_obj_set_pos(s_chip, s_chip_x, CHIP_Y);
    }
    chip_set_visible(true);
}

bool ma_face_overlay_chip_hit(int32_t x, int32_t y)
{
    if (!s_built || !s_chip_want) {
        return false;
    }
    /* the chip grown by the 12 px extended click area, and everything above it down to the screen edge */
    return x >= s_chip_x - CHIP_EXT_CLICK && x < s_chip_x + s_chip_w + CHIP_EXT_CLICK && y >= 0 &&
           y < CHIP_Y + CHIP_H + CHIP_EXT_CLICK;
}

/* ---- the card (D-05): a flat panel over the current screen, rebuilt only when the row count changes ---- */

#define CARD_X 48
#define CARD_Y 96
#define CARD_W 384
#define CARD_RADIUS 32
#define CARD_PAD 24
#define CARD_ROW_H 56
#define CARD_NAME_W 200
#define CARD_TIME_W 136
#define CARD_TIMEOUT_MS 5000
#define COLOR_CARD_FILL 0x1B2126

static lv_obj_t *s_card;
static lv_obj_t *s_card_name[3];
static lv_obj_t *s_card_time[3];
static uint8_t s_card_n;
static uint32_t s_card_deadline_ms;
static volatile bool s_card_flag; /* readable from any task (ma_face_card_open) */

static lv_obj_t *card_label(lv_obj_t *parent, const lv_font_t *font, int32_t x, int32_t y, int32_t w,
                            lv_text_align_t align)
{
    lv_obj_t *l = lv_label_create(parent);
    if (l == NULL) {
        return NULL;
    }
    lv_obj_remove_flag(l, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_label_set_long_mode(l, LV_LABEL_LONG_DOT);
    const int32_t h = lv_font_get_line_height(font);
    lv_obj_set_size(l, w, h);
    lv_obj_set_pos(l, x, y + (CARD_ROW_H - h) / 2);
    lv_obj_set_style_text_font(l, font, 0);
    lv_obj_set_style_text_color(l, lv_color_hex(COLOR_TEXT), 0);
    lv_obj_set_style_text_align(l, align, 0);
    lv_label_set_text(l, "");
    return l;
}

static void card_close(void)
{
    if (s_card != NULL) {
        lv_obj_delete(s_card); /* the rows go with it */
    }
    s_card = NULL;
    memset(s_card_name, 0, sizeof(s_card_name));
    memset(s_card_time, 0, sizeof(s_card_time));
    s_card_n = 0;
    s_card_flag = false;
}

static void card_fill(uint32_t now_ms)
{
    ma_face_timers_t v;
    timers_view(now_ms, &v);
    for (unsigned i = 0; i < s_card_n && i < v.n; i++) {
        char name[48];
        char clock[16];
        (void)ma_face_card_name(v.e[i].name, i + 1, name, sizeof(name));
        (void)ma_face_fmt_clock(v.e[i].remaining_s, clock, sizeof(clock));
        if (strcmp(lv_label_get_text(s_card_name[i]), name) != 0) {
            lv_label_set_text(s_card_name[i], name);
        }
        if (strcmp(lv_label_get_text(s_card_time[i]), clock) != 0) {
            lv_label_set_text(s_card_time[i], clock);
        }
    }
}

static bool card_build(unsigned n, lv_obj_t *top)
{
    card_close();
    lv_obj_t *p = lv_obj_create(top);
    if (p == NULL) {
        return false;
    }
    lv_obj_remove_style_all(p);
    lv_obj_remove_flag(p, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_size(p, CARD_W, 2 * CARD_PAD + CARD_ROW_H * (int32_t)n);
    lv_obj_set_pos(p, CARD_X, CARD_Y);
    lv_obj_set_style_radius(p, CARD_RADIUS, 0);
    lv_obj_set_style_bg_color(p, lv_color_hex(COLOR_CARD_FILL), 0);
    lv_obj_set_style_bg_opa(p, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(p, 0, 0);
    lv_obj_set_style_shadow_width(p, 0, 0);
    s_card = p;
    for (unsigned i = 0; i < n; i++) {
        const int32_t y = CARD_PAD + CARD_ROW_H * (int32_t)i;
        s_card_name[i] = card_label(p, &lv_font_montserrat_24, CARD_PAD, y, CARD_NAME_W, LV_TEXT_ALIGN_LEFT);
        s_card_time[i] = card_label(p, &lv_font_montserrat_32, CARD_W - CARD_PAD - CARD_TIME_W, y,
                                    CARD_TIME_W, LV_TEXT_ALIGN_RIGHT);
        if (s_card_name[i] == NULL || s_card_time[i] == NULL) {
            card_close();
            return false;
        }
    }
    s_card_n = (uint8_t)n;
    s_card_flag = true;
    return true;
}

void ma_face_overlay_card_set(bool open, uint32_t now_ms)
{
    if (!s_built) {
        return;
    }
    if (!open) {
        card_close();
        return;
    }
    if (s_timers.n == 0) {
        return; /* nothing to list */
    }
    if (s_card == NULL || s_card_n != s_timers.n) {
        if (!card_build(s_timers.n, lv_display_get_layer_top(s_disp))) {
            ESP_LOGW(TAG, "card objects could not be created");
            return;
        }
    }
    s_card_deadline_ms = now_ms + CARD_TIMEOUT_MS;
    card_fill(now_ms);
}

bool ma_face_overlay_card_is_open(void)
{
    return s_card_flag;
}

/* ---- the camera dot (D-16, PRES-03) ---- */

#define DOT_X 456
#define DOT_SIZE 16
#define DOT_FADE_MS 160
#define COLOR_DOT 0xFF6B6B

static lv_obj_t *s_dot;
static bool s_dot_want;          /* the stream is open: shown, or fading in */
static int32_t s_dot_opa;
static uint32_t s_dot_lit_ms;    /* time the dot has been lit since boot: drives the burn-in shift */
static uint32_t s_dot_last_ms;
static uint32_t s_dot_minutes = UINT32_MAX;

static void dot_opa_exec(void *var, int32_t o)
{
    (void)var;
    s_dot_opa = o;
    lv_obj_set_style_bg_opa(s_dot, (lv_opa_t)o, 0);
}

static void dot_fade_done(lv_anim_t *a)
{
    (void)a;
    if (s_dot_opa == 0) {
        lv_obj_add_flag(s_dot, LV_OBJ_FLAG_HIDDEN);
    }
}

void ma_face_overlay_set_dot(bool stream_open)
{
    if (!s_built) {
        return;
    }
    const bool want = ma_face_dot_visible(stream_open); /* exactly the stream, never the presence setting */
    if (want == s_dot_want) {
        return;
    }
    s_dot_want = want;
    lv_anim_delete(&s_dot_opa, dot_opa_exec);
    if (want) {
        lv_obj_remove_flag(s_dot, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(s_dot); /* above anything that was put on the top layer after it */
    }
    lv_anim_t a;
    lv_anim_init(&a);
    lv_anim_set_var(&a, &s_dot_opa);
    lv_anim_set_exec_cb(&a, dot_opa_exec);
    lv_anim_set_values(&a, s_dot_opa, want ? LV_OPA_COVER : LV_OPA_TRANSP);
    lv_anim_set_duration(&a, DOT_FADE_MS);
    lv_anim_set_path_cb(&a, lv_anim_path_linear);
    lv_anim_set_completed_cb(&a, dot_fade_done);
    lv_anim_start(&a);
}

/* Burn-in: the centre follows ma_face_dot_y(minutes lit), a new row every 10 minutes lit. */
static void dot_tick(uint32_t now_ms)
{
    if (s_dot_want) {
        s_dot_lit_ms += now_ms - s_dot_last_ms;
    }
    s_dot_last_ms = now_ms;
    const uint32_t minutes = s_dot_lit_ms / 60000u;
    if (minutes != s_dot_minutes) {
        s_dot_minutes = minutes;
        lv_obj_set_pos(s_dot, DOT_X, ma_face_dot_y(minutes) - DOT_SIZE / 2);
    }
}

/* ---- sleep stages (D-18) ---- */

#define DIM_PCT 20
#define RAMP_SLOW_MS 1000
#define RAMP_WAKE_MS 300

static lv_obj_t *s_cover;        /* full-screen black on the top layer, below the chip and the dot: Dot-only */
static int32_t s_bright;         /* the brightness this module has driven, percent */
static int32_t s_bright_sent = -1;
static int32_t s_saved = 100;    /* the saved brightness, read from the display service on leaving ACTIVE */

static void bright_exec(void *var, int32_t v)
{
    (void)var;
    s_bright = v;
    if (v != s_bright_sent) { /* a panel command only when the whole percent changed */
        s_bright_sent = v;
        (void)display_service_set_brightness((uint8_t)v);
    }
}

static void cover_show(bool shown)
{
    if (shown) {
        lv_obj_remove_flag(s_cover, LV_OBJ_FLAG_HIDDEN);
    } else {
        lv_obj_add_flag(s_cover, LV_OBJ_FLAG_HIDDEN);
    }
}

static void ramp_finished(void)
{
    if (s_stage == MA_FACE_STAGE_OFF) {
        /* the fade to 0 is done: cover the face, switch the panel off, and let the caller pause the eyes */
        cover_show(true);
        s_dark = true;
        esp_err_t err = display_service_set_panel_enabled(false);
        if (err != ESP_OK) {
            ESP_LOGW(TAG, "panel off: %s", esp_err_to_name(err)); /* stays lit at 0%, still dark */
        }
        chip_refresh(lv_tick_get());
    }
}

static void ramp_done_cb(lv_anim_t *a)
{
    (void)a;
    ramp_finished();
}

/* One lv_anim drives the percent; nothing else is touched during the ramp. */
static void ramp_to(int32_t to, uint32_t ms, lv_anim_path_cb_t path)
{
    lv_anim_delete(&s_bright, bright_exec);
    if (s_bright == to) {
        bright_exec(&s_bright, to);
        ramp_finished();
        return;
    }
    lv_anim_t a;
    lv_anim_init(&a);
    lv_anim_set_var(&a, &s_bright);
    lv_anim_set_exec_cb(&a, bright_exec);
    lv_anim_set_values(&a, s_bright, to);
    lv_anim_set_duration(&a, ms);
    lv_anim_set_path_cb(&a, path);
    lv_anim_set_completed_cb(&a, ramp_done_cb);
    lv_anim_start(&a);
}

/* The panel must scan again before anything is shown on it: enable it at 0% (the ramp raises it). */
static void panel_on_at_zero(void)
{
    if (!display_service_panel_enabled()) {
        s_bright_sent = -1;
        bright_exec(&s_bright, 0);
        esp_err_t err = display_service_set_panel_enabled(true);
        if (err != ESP_OK) {
            ESP_LOGW(TAG, "panel on: %s", esp_err_to_name(err));
        }
    }
}

void ma_face_overlay_set_stage(ma_face_stage_t s)
{
    if (!s_built || s == s_stage) {
        return;
    }
    const ma_face_stage_t from = s_stage;
    if (from == MA_FACE_STAGE_ACTIVE && lv_anim_get(&s_bright, bright_exec) == NULL) {
        /* the brightness the user set, read once as the stage leaves ACTIVE (not while a wake ramp still runs) */
        uint8_t b = 0;
        if (display_service_get_brightness(&b) == ESP_OK) {
            s_saved = b;
        }
        s_bright = s_saved;
        s_bright_sent = s_saved;
    }
    int32_t dim = s_saved * DIM_PCT / 100;
    if (dim < 1 && s_saved > 0) {
        dim = 1;
    }
    s_stage = s;
    switch (s) {
    case MA_FACE_STAGE_ACTIVE:
        panel_on_at_zero();
        cover_show(false);
        s_dark = false;
        chip_refresh(lv_tick_get());
        ramp_to(s_saved, RAMP_WAKE_MS, lv_anim_path_ease_out);
        break;
    case MA_FACE_STAGE_DIM:
        panel_on_at_zero();
        cover_show(false);
        s_dark = false;
        chip_refresh(lv_tick_get());
        ramp_to(dim, RAMP_SLOW_MS, lv_anim_path_ease_in_out);
        break;
    case MA_FACE_STAGE_OFF:
        card_close();
        ramp_to(0, RAMP_SLOW_MS, lv_anim_path_ease_in_out); /* the cover, the panel and the pause follow the fade */
        break;
    case MA_FACE_STAGE_DOT_ONLY:
    default:
        card_close();
        panel_on_at_zero();
        cover_show(true); /* every face object is hidden at once; the dot above it stays lit */
        s_dark = true;
        chip_refresh(lv_tick_get());
        ramp_to(dim, RAMP_SLOW_MS, lv_anim_path_ease_in_out);
        break;
    }
}

ma_face_stage_t ma_face_overlay_stage(void)
{
    return s_stage;
}

bool ma_face_overlay_stage_pauses_face(void)
{
    return s_dark;
}

/* ---- the 1 s timer ---- */

static void second_cb(lv_timer_t *t)
{
    (void)t;
    const uint32_t now = lv_tick_get();
    chip_refresh(now);
    if (s_card != NULL) {
        card_fill(now);
    }
}

void ma_face_overlay_tick(uint32_t now_ms)
{
    dot_tick(now_ms);
    if (s_card != NULL && (int32_t)(now_ms - s_card_deadline_ms) >= 0) {
        card_close(); /* 5,000 ms without a touch (a touch closes it at once) */
    }
}

void ma_face_overlay_set_timers(const ma_face_timers_t *t, uint32_t now_ms)
{
    if (!s_built) {
        return;
    }
    if (t == NULL) {
        memset(&s_timers, 0, sizeof(s_timers));
    } else {
        s_timers = *t;
        if (s_timers.n > 3) {
            s_timers.n = 3;
        }
    }
    s_timers_t0 = now_ms;
    chip_refresh(now_ms);
    if (s_card != NULL) {
        if (s_timers.n == 0) {
            card_close(); /* the last timer ended */
        } else if (s_card_n != s_timers.n) {
            const uint32_t keep = s_card_deadline_ms;
            ma_face_overlay_card_set(true, now_ms);
            s_card_deadline_ms = keep;
        } else {
            card_fill(now_ms);
        }
    }
}

/* ---- build ---- */

static lv_obj_t *make_chip(lv_obj_t *top)
{
    lv_obj_t *c = lv_label_create(top);
    if (c == NULL) {
        return NULL;
    }
    lv_obj_remove_flag(c, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_label_set_long_mode(c, LV_LABEL_LONG_DOT);
    lv_obj_set_size(c, CHIP_MAX_W, CHIP_H);
    lv_obj_set_pos(c, (SCREEN_W - CHIP_MAX_W) / 2, CHIP_Y);
    lv_obj_set_style_text_font(c, &lv_font_montserrat_24, 0);
    lv_obj_set_style_text_color(c, lv_color_hex(COLOR_TEXT), 0);
    lv_obj_set_style_text_align(c, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_set_style_bg_color(c, lv_color_hex(COLOR_CHIP_FILL), 0);
    lv_obj_set_style_bg_opa(c, LV_OPA_TRANSP, 0);
    lv_obj_set_style_text_opa(c, LV_OPA_TRANSP, 0);
    lv_obj_set_style_radius(c, 20, 0);
    lv_obj_set_style_pad_hor(c, CHIP_PAD_HOR, 0);
    lv_obj_set_style_pad_ver(c, 8, 0);
    lv_obj_set_ext_click_area(c, CHIP_EXT_CLICK);
    lv_label_set_text(c, "");
    lv_obj_add_flag(c, LV_OBJ_FLAG_HIDDEN);
    return c;
}

static lv_obj_t *make_cover(lv_obj_t *top)
{
    lv_obj_t *c = lv_obj_create(top);
    if (c == NULL) {
        return NULL;
    }
    lv_obj_remove_style_all(c);
    lv_obj_remove_flag(c, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_size(c, SCREEN_W, SCREEN_W);
    lv_obj_set_pos(c, 0, 0);
    lv_obj_set_style_bg_color(c, lv_color_hex(0x000000), 0);
    lv_obj_set_style_bg_opa(c, LV_OPA_COVER, 0);
    lv_obj_add_flag(c, LV_OBJ_FLAG_HIDDEN);
    return c;
}

static lv_obj_t *make_dot(lv_obj_t *top)
{
    lv_obj_t *d = lv_obj_create(top);
    if (d == NULL) {
        return NULL;
    }
    lv_obj_remove_style_all(d);
    lv_obj_remove_flag(d, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_size(d, DOT_SIZE, DOT_SIZE);
    lv_obj_set_pos(d, DOT_X, ma_face_dot_y(0) - DOT_SIZE / 2);
    lv_obj_set_style_radius(d, LV_RADIUS_CIRCLE, 0);
    lv_obj_set_style_bg_color(d, lv_color_hex(COLOR_DOT), 0);
    lv_obj_set_style_bg_opa(d, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(d, 0, 0);
    lv_obj_set_style_shadow_width(d, 0, 0);
    lv_obj_add_flag(d, LV_OBJ_FLAG_HIDDEN);
    return d;
}

/* ---- the camera consent prompt (plan 05-08, D-13, D-14): geometry from ma_face_model.h, copy from the 05-UI-SPEC addendum ---- */

#define CONSENT_PAD 24
#define CONSENT_RADIUS 32
#define CONSENT_BTN_RADIUS 36
#define COLOR_CONSENT_FILL 0x1B2126
#define COLOR_CONSENT_DIM 0x8A97A0
#define COLOR_CONSENT_DENY 0x2A323A
#define COLOR_CONSENT_ALLOW 0xF2F6F8
#define COLOR_BLACK 0x000000
#define CONSENT_TITLE_Y 136 /* absolute y of the title and the rest, as the addendum gives them */
#define CONSENT_BODY_Y 184
#define CONSENT_HINT_Y 264

static lv_obj_t *s_consent;
static volatile bool s_consent_flag; /* readable from any task (ma_face_consent_open) */

static lv_obj_t *consent_label(lv_obj_t *parent, const lv_font_t *font, uint32_t rgb, int32_t x, int32_t y,
                               int32_t w, int32_t h, lv_text_align_t align, lv_label_long_mode_t mode,
                               const char *text)
{
    lv_obj_t *l = lv_label_create(parent);
    if (l == NULL) {
        return NULL;
    }
    lv_obj_remove_flag(l, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_label_set_long_mode(l, mode);
    lv_obj_set_size(l, w, h);
    lv_obj_set_pos(l, x, y);
    lv_obj_set_style_text_font(l, font, 0);
    lv_obj_set_style_text_color(l, lv_color_hex(rgb), 0);
    lv_obj_set_style_text_align(l, align, 0);
    lv_label_set_text(l, text);
    return l;
}

/* A button: a filled rounded box at its model position with its label centred; two objects. */
static bool consent_button(lv_obj_t *panel, int32_t abs_x, uint32_t fill, uint32_t text_rgb, const char *text)
{
    lv_obj_t *b = lv_obj_create(panel);
    if (b == NULL) {
        return false;
    }
    lv_obj_remove_style_all(b);
    lv_obj_remove_flag(b, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_size(b, MA_FACE_CONSENT_BTN_W, MA_FACE_CONSENT_BTN_H);
    lv_obj_set_pos(b, abs_x - MA_FACE_CONSENT_PANEL_X, MA_FACE_CONSENT_BTN_Y - MA_FACE_CONSENT_PANEL_Y);
    lv_obj_set_style_radius(b, CONSENT_BTN_RADIUS, 0);
    lv_obj_set_style_bg_color(b, lv_color_hex(fill), 0);
    lv_obj_set_style_bg_opa(b, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(b, 0, 0);
    lv_obj_set_style_shadow_width(b, 0, 0);
    const int32_t h = lv_font_get_line_height(&lv_font_montserrat_24);
    return consent_label(b, &lv_font_montserrat_24, text_rgb, 0, (MA_FACE_CONSENT_BTN_H - h) / 2,
                         MA_FACE_CONSENT_BTN_W, h, LV_TEXT_ALIGN_CENTER, LV_LABEL_LONG_CLIP, text) != NULL;
}

static void consent_close(void)
{
    if (s_consent != NULL) {
        lv_obj_delete(s_consent); /* all 8 objects go with the panel */
    }
    s_consent = NULL;
    s_consent_flag = false;
}

static bool consent_build(lv_obj_t *top)
{
    consent_close();
    lv_obj_t *p = lv_obj_create(top);
    if (p == NULL) {
        return false;
    }
    lv_obj_remove_style_all(p);
    lv_obj_remove_flag(p, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_size(p, MA_FACE_CONSENT_PANEL_W, MA_FACE_CONSENT_PANEL_H);
    lv_obj_set_pos(p, MA_FACE_CONSENT_PANEL_X, MA_FACE_CONSENT_PANEL_Y);
    lv_obj_set_style_radius(p, CONSENT_RADIUS, 0);
    lv_obj_set_style_bg_color(p, lv_color_hex(COLOR_CONSENT_FILL), 0);
    lv_obj_set_style_bg_opa(p, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(p, 0, 0);
    lv_obj_set_style_shadow_width(p, 0, 0);
    /* z-order: just above the stage cover, so the chip, the card and the dot (created later) stay above it */
    lv_obj_move_to_index(p, s_cover != NULL ? (int32_t)lv_obj_get_index(s_cover) + 1 : 0);
    s_consent = p;
    const int32_t inner_w = MA_FACE_CONSENT_PANEL_W - 2 * CONSENT_PAD;
    const int32_t title_h = lv_font_get_line_height(&lv_font_montserrat_32);
    const int32_t line20 = lv_font_get_line_height(&lv_font_montserrat_20);
    const int32_t oy = MA_FACE_CONSENT_PANEL_Y;
    bool ok = consent_label(p, &lv_font_montserrat_32, COLOR_TEXT, CONSENT_PAD, CONSENT_TITLE_Y - oy, inner_w,
                            title_h, LV_TEXT_ALIGN_CENTER, LV_LABEL_LONG_CLIP, "Turn on the camera?") != NULL;
    ok = ok && consent_label(p, &lv_font_montserrat_20, COLOR_CONSENT_DIM, CONSENT_PAD, CONSENT_BODY_Y - oy,
                             inner_w, 3 * line20, LV_TEXT_ALIGN_LEFT, LV_LABEL_LONG_WRAP,
                             "A settings change asked to start the camera for presence. Frames never leave the device.") != NULL;
    ok = ok && consent_label(p, &lv_font_montserrat_20, COLOR_CONSENT_DIM, CONSENT_PAD, CONSENT_HINT_Y - oy, inner_w,
                             line20, LV_TEXT_ALIGN_LEFT, LV_LABEL_LONG_CLIP, "No answer in 30 s means no.") != NULL;
    ok = ok && consent_button(p, MA_FACE_CONSENT_DENY_X, COLOR_CONSENT_DENY, COLOR_TEXT, "Deny");
    ok = ok && consent_button(p, MA_FACE_CONSENT_ALLOW_X, COLOR_CONSENT_ALLOW, COLOR_BLACK, "Allow");
    if (!ok) {
        consent_close();
        return false;
    }
    s_consent_flag = true;
    return true;
}

void ma_face_overlay_consent_set(bool open, uint32_t now_ms)
{
    (void)now_ms;
    if (!s_built) {
        return;
    }
    if (!open) {
        consent_close();
        return;
    }
    if (s_consent != NULL) {
        return; /* already up: a repeat does not rebuild */
    }
    card_close(); /* the prompt owns the screen; the card would only sit under it */
    if (!consent_build(lv_display_get_layer_top(s_disp))) {
        ESP_LOGW(TAG, "consent prompt objects could not be created");
    }
}

bool ma_face_overlay_consent_is_open(void)
{
    return s_consent_flag;
}

bool ma_face_overlay_build(lv_display_t *disp)
{
    ma_mem_mark("overlay.pre");
    bool ok = false;
    if (s_built) {
        ok = true;
    } else if (disp != NULL) {
        lv_obj_t *top = lv_display_get_layer_top(disp);
        /* z-order, bottom to top: cover, chip, dot (the card is added above the chip on open) */
        s_cover = (top != NULL) ? make_cover(top) : NULL;
        s_chip = (s_cover != NULL) ? make_chip(top) : NULL;
        s_dot = (s_chip != NULL) ? make_dot(top) : NULL;
        if (s_dot != NULL && lv_timer_create(second_cb, 1000, NULL) != NULL) {
            s_disp = disp;
            s_chip_want = false;
            s_chip_opa = 0;
            s_chip_text[0] = '\0';
            s_dot_want = false;
            s_dot_opa = 0;
            memset(&s_timers, 0, sizeof(s_timers));
            s_built = true;
            ok = true;
        } else {
            if (s_dot != NULL) {
                lv_obj_delete(s_dot);
            }
            if (s_chip != NULL) {
                lv_obj_delete(s_chip);
            }
            if (s_cover != NULL) {
                lv_obj_delete(s_cover);
            }
            s_dot = s_chip = s_cover = NULL;
        }
    }
    if (!ok) {
        ESP_LOGW(TAG, "overlay objects could not be created");
    }
    ma_mem_mark("overlay.post");
    return ok;
}
