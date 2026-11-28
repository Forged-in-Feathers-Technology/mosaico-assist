/*
 * ma_face_strip: the swipe-up control strip (D-11, VOX-06; UI-SPEC "Interaction Contract").
 * Surface #1B2126 at x 24..456, y 336..456, radius 32; mic toggle (circle 72), speaker glyph,
 * volume slider 0..100 step 5 and the percent label, plus the text label "Mic on" / "Mic off" in
 * the top padding (the non-colour cue for the toggle).
 *
 * LVGL task only. Callbacks run on the LVGL task and must return fast: the receiver posts to its
 * own queue. The strip never starts or cancels a turn.
 */
#include <stdio.h>
#include <string.h>

#include "ma_face_internal.h"

#define STRIP_X 24
#define STRIP_Y 336
#define STRIP_W 432
#define STRIP_H 120
#define STRIP_OFF_Y 480
#define SLIDE_MS 220
#define HIDE_AFTER_MS 5000

static lv_obj_t *s_strip;
static lv_obj_t *s_mic_btn;
static lv_obj_t *s_speaker;
static lv_obj_t *s_slider;
static lv_obj_t *s_pct;
static lv_obj_t *s_mic_text;
static ma_face_icon_t s_icon;
static ma_face_strip_cbs_t s_cbs;
static bool s_wanted;
static bool s_muted;
static int s_volume = 80; /* PR-04 first-boot default; the owner restores the saved value */
static uint32_t s_touched_ms;
static bool s_quiet; /* programmatic updates must not call back */

static void slide_exec(void *var, int32_t y)
{
    (void)var;
    lv_obj_set_y(s_strip, y);
}

static void slide_done(lv_anim_t *a)
{
    (void)a;
    if (!s_wanted) {
        lv_obj_add_flag(s_strip, LV_OBJ_FLAG_HIDDEN);
    }
}

void ma_face_strip_show(bool show, uint32_t now_ms)
{
    if (s_strip == NULL) {
        return;
    }
    if (show == s_wanted) {
        if (show) {
            s_touched_ms = now_ms;
        }
        return;
    }
    s_wanted = show;
    s_touched_ms = now_ms;
    lv_anim_delete(s_strip, slide_exec);
    if (show) {
        lv_obj_remove_flag(s_strip, LV_OBJ_FLAG_HIDDEN);
    }
    lv_anim_t a;
    lv_anim_init(&a);
    lv_anim_set_var(&a, s_strip);
    lv_anim_set_exec_cb(&a, slide_exec);
    lv_anim_set_values(&a, lv_obj_get_y(s_strip), show ? STRIP_Y : STRIP_OFF_Y);
    lv_anim_set_duration(&a, SLIDE_MS);
    lv_anim_set_path_cb(&a, lv_anim_path_ease_out);
    lv_anim_set_completed_cb(&a, slide_done);
    lv_anim_start(&a);
}

bool ma_face_strip_wanted(void)
{
    return s_wanted;
}

void ma_face_strip_touched(uint32_t now_ms)
{
    s_touched_ms = now_ms;
}

void ma_face_strip_tick(uint32_t now_ms)
{
    if (s_wanted && (int32_t)(now_ms - s_touched_ms) >= HIDE_AFTER_MS) {
        ma_face_strip_show(false, now_ms);
    }
}

/* ---- widgets in step with the values ---- */

static void paint_volume(void)
{
    char buf[8];
    (void)snprintf(buf, sizeof(buf), "%d%%", s_volume);
    lv_label_set_text(s_pct, buf);
    lv_label_set_text(s_speaker, s_volume == 0 ? LV_SYMBOL_MUTE : LV_SYMBOL_VOLUME_MID);
    s_quiet = true;
    lv_slider_set_value(s_slider, s_volume, LV_ANIM_OFF);
    s_quiet = false;
}

static void paint_muted(void)
{
    ma_face_icon_show_slash(&s_icon, s_muted);
    lv_label_set_text(s_mic_text, s_muted ? "Mic off" : "Mic on");
    lv_obj_set_style_text_color(s_mic_text, lv_color_hex(s_muted ? 0xFF6B6B : 0x8A97A0), 0);
}

void ma_face_strip_set_volume(int pct)
{
    if (s_strip == NULL) {
        return;
    }
    if (pct < 0) {
        pct = 0;
    } else if (pct > 100) {
        pct = 100;
    }
    s_volume = pct;
    paint_volume();
}

void ma_face_strip_set_muted(bool muted)
{
    if (s_strip == NULL) {
        return;
    }
    s_muted = muted;
    paint_muted();
}

void ma_face_strip_set_cbs(const ma_face_strip_cbs_t *cbs)
{
    if (cbs != NULL) {
        s_cbs = *cbs;
    } else {
        memset(&s_cbs, 0, sizeof(s_cbs));
    }
}

/* ---- events ---- */

static void mic_clicked_cb(lv_event_t *e)
{
    (void)e;
    s_touched_ms = lv_tick_get();
    s_muted = !s_muted; /* the icon follows at once; set_muted() from the owner confirms it */
    paint_muted();
    if (s_cbs.on_mute != NULL) {
        s_cbs.on_mute(s_muted, s_cbs.ctx);
    }
}

static void slider_cb(lv_event_t *e)
{
    if (s_quiet) {
        return;
    }
    s_touched_ms = lv_tick_get();
    const lv_event_code_t code = lv_event_get_code(e);
    int v = (int)lv_slider_get_value(s_slider);
    int stepped = ((v + 2) / 5) * 5; /* step 5 */
    if (stepped > 100) {
        stepped = 100;
    }
    if (code == LV_EVENT_VALUE_CHANGED) {
        if (stepped == s_volume) {
            return;
        }
        s_volume = stepped;
        paint_volume();
        if (s_cbs.on_volume != NULL) {
            s_cbs.on_volume(s_volume, false, s_cbs.ctx);
        }
    } else if (code == LV_EVENT_RELEASED) {
        s_volume = stepped;
        paint_volume();
        if (s_cbs.on_volume != NULL) {
            s_cbs.on_volume(s_volume, true, s_cbs.ctx);
        }
    }
}

static lv_obj_t *strip_label(lv_obj_t *parent, const lv_font_t *font, uint32_t rgb, int32_t x,
                             int32_t y, int32_t w, int32_t h, lv_text_align_t align)
{
    lv_obj_t *l = lv_label_create(parent);
    if (l == NULL) {
        return NULL;
    }
    lv_obj_remove_flag(l, LV_OBJ_FLAG_CLICKABLE | LV_OBJ_FLAG_SCROLLABLE);
    lv_label_set_long_mode(l, LV_LABEL_LONG_CLIP);
    lv_obj_set_pos(l, x, y);
    lv_obj_set_size(l, w, h);
    lv_obj_set_style_text_font(l, font, 0);
    lv_obj_set_style_text_color(l, lv_color_hex(rgb), 0);
    lv_obj_set_style_text_align(l, align, 0);
    return l;
}

bool ma_face_strip_build(lv_obj_t *screen)
{
    lv_obj_t *strip = lv_obj_create(screen);
    if (strip == NULL) {
        return false;
    }
    lv_obj_remove_style_all(strip);
    lv_obj_remove_flag(strip, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(strip, LV_OBJ_FLAG_HIDDEN);
    lv_obj_set_pos(strip, STRIP_X, STRIP_OFF_Y);
    lv_obj_set_size(strip, STRIP_W, STRIP_H);
    lv_obj_set_style_radius(strip, 32, 0);
    lv_obj_set_style_bg_color(strip, lv_color_hex(0x1B2126), 0);
    lv_obj_set_style_bg_opa(strip, LV_OPA_COVER, 0);
    s_strip = strip;

    /* mic toggle: circle 72 at x 48..120, y 360..432 (strip coordinates: x 24, y 24) */
    lv_obj_t *btn = lv_obj_create(strip);
    if (btn == NULL) {
        return false;
    }
    lv_obj_remove_style_all(btn);
    lv_obj_remove_flag(btn, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(btn, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_pos(btn, 24, 24);
    lv_obj_set_size(btn, 72, 72);
    lv_obj_set_style_radius(btn, 36, 0);
    lv_obj_set_style_bg_color(btn, lv_color_hex(0x2A323A), 0);
    lv_obj_set_style_bg_opa(btn, LV_OPA_COVER, 0);
    lv_obj_add_event_cb(btn, mic_clicked_cb, LV_EVENT_CLICKED, NULL);
    s_mic_btn = btn;
    if (!ma_face_icon_create(&s_icon, btn, 16, 16, 40, 0xF2F6F8, 0xFF6B6B, 0x2A323A)) {
        return false;
    }

    /* speaker glyph x 136..168 (24 px font), slider x 176..368, percent x 376..432 */
    s_speaker = strip_label(strip, &lv_font_montserrat_24, 0x8A97A0, 112, 46, 32, 27,
                            LV_TEXT_ALIGN_CENTER);
    s_slider = lv_slider_create(strip);
    s_pct = strip_label(strip, &lv_font_montserrat_20, 0xF2F6F8, 352, 49, 56, 22,
                        LV_TEXT_ALIGN_RIGHT);
    /* "Mic on" / "Mic off": 304 x 24 box at x 128..432, y 336..360, right aligned */
    s_mic_text = strip_label(strip, &lv_font_montserrat_20, 0x8A97A0, 104, 0, 304, 24,
                             LV_TEXT_ALIGN_RIGHT);
    if (s_speaker == NULL || s_slider == NULL || s_pct == NULL || s_mic_text == NULL) {
        return false;
    }

    lv_obj_set_pos(s_slider, 152, 52);
    lv_obj_set_size(s_slider, 192, 16);
    lv_slider_set_range(s_slider, 0, 100);
    lv_obj_set_ext_click_area(s_slider, 16);
    lv_obj_set_style_radius(s_slider, 8, LV_PART_MAIN);
    lv_obj_set_style_bg_color(s_slider, lv_color_hex(0x2A323A), LV_PART_MAIN);
    lv_obj_set_style_bg_opa(s_slider, LV_OPA_COVER, LV_PART_MAIN);
    lv_obj_set_style_radius(s_slider, 8, LV_PART_INDICATOR);
    lv_obj_set_style_bg_color(s_slider, lv_color_hex(0x9DB4C0), LV_PART_INDICATOR);
    lv_obj_set_style_bg_opa(s_slider, LV_OPA_COVER, LV_PART_INDICATOR);
    lv_obj_set_style_bg_color(s_slider, lv_color_hex(0xF2F6F8), LV_PART_KNOB);
    lv_obj_set_style_bg_opa(s_slider, LV_OPA_COVER, LV_PART_KNOB);
    lv_obj_set_style_radius(s_slider, LV_RADIUS_CIRCLE, LV_PART_KNOB);
    lv_obj_set_style_pad_all(s_slider, 12, LV_PART_KNOB); /* knob 16 + 2 x 12 = 40 */
    lv_obj_add_event_cb(s_slider, slider_cb, LV_EVENT_VALUE_CHANGED, NULL);
    lv_obj_add_event_cb(s_slider, slider_cb, LV_EVENT_RELEASED, NULL);

    paint_volume();
    paint_muted();
    return true;
}
