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

static bool chip_allowed(void)
{
    return true; /* the stage rule (no chip while the face is dark) is added with the sleep stages */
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

/* ---- the 1 s timer ---- */

static void second_cb(lv_timer_t *t)
{
    (void)t;
    chip_refresh(lv_tick_get());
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

bool ma_face_overlay_build(lv_display_t *disp)
{
    ma_mem_mark("overlay.pre");
    bool ok = false;
    if (s_built) {
        ok = true;
    } else if (disp != NULL) {
        lv_obj_t *top = lv_display_get_layer_top(disp);
        s_chip = (top != NULL) ? make_chip(top) : NULL;
        if (s_chip != NULL) {
            s_disp = disp;
            s_chip_want = false;
            s_chip_opa = 0;
            s_chip_text[0] = '\0';
            memset(&s_timers, 0, sizeof(s_timers));
            if (lv_timer_create(second_cb, 1000, NULL) != NULL) {
                s_built = true;
                ok = true;
            } else {
                lv_obj_delete(s_chip);
                s_chip = NULL;
            }
        }
    }
    if (!ok) {
        ESP_LOGW(TAG, "overlay objects could not be created");
    }
    ma_mem_mark("overlay.post");
    return ok;
}
