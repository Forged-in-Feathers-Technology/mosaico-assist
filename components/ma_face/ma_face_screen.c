/*
 * ma_face_screen: the agent screen renderer (plan 04-17, UI-04, UI-05, D-10, D-11, D-25).
 *
 * The hub (any task) calls ma_face_screen_show / _box_start / _hide; they only copy into a small
 * pending record under a mutex. The LVGL task applies the record from the face tick
 * (ma_face_screen_tick): a show builds a new 480 x 480 screen (#000000), loads it through the face's
 * display session and deletes it again on hide; nothing is cached. Every screen is built on one common
 * frame (the static Homie mark of D-25, the optional title and footer, the expiry bar) and then gets
 * its kind's body widget (text from plan 04-17; list, number, chart and homie from plan 04-18).
 *
 * The agent never draws: every string reaches the screen through lv_label_set_text after the
 * validator's sanitizer, and no colour, size, position or font comes from the spec (D-11). The timer
 * chip and the camera dot live on lv_layer_top and stay above this screen.
 */
#include <stdbool.h>
#include <string.h>

#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "ma_face_internal.h"
#include "ma_memprobe.h"
#include "ma_screen_spec.h"

static const char *TAG = "ma_face_scr";

#define SCR_W 480
#define SCR_H 480
#define COLOR_BG 0x000000
#define COLOR_TEXT 0xF2F6F8
#define COLOR_MUTED 0x8A97A0
#define COLOR_MARK 0xB69CFF
#define COLOR_TRACK 0x2A323A
#define COLOR_FEATURE 0x000000
#define TITLE_X 80
#define TITLE_Y 76
#define TITLE_W 320
#define TITLE_H 24
#define BODY_X 48
#define BODY_Y 112
#define BODY_W 384
#define BODY_H 280
#define FOOTER_X 48
#define FOOTER_Y 400
#define FOOTER_H 22
#define BAR_X 48
#define BAR_Y 444
#define BAR_W 384
#define BAR_H 4
#define BIG_TEXT_MAX 84 /* at most this many characters draw at 32 px, else 24 px */

/* ---- hub side: the pending record (any task, guarded by s_mx) ---- */

static SemaphoreHandle_t s_mx;
static display_service_session_handle_t s_session;
static lv_obj_t *s_face_screen;

static struct {
    bool show;
    uint32_t show_seq;
    bool box;
    uint32_t box_seq;
    uint32_t box_ms;
    bool hide;
    uint32_t hide_seq;
} s_pend;
static ma_screen_spec_t s_pend_spec;

static volatile bool s_pub_shown; /* a screen is up or about to be (any task) */
static uint32_t s_pub_seq;

/* ---- LVGL side ---- */

static ma_screen_spec_t s_spec; /* the spec of the live screen (LVGL task only) */
static lv_obj_t *s_scr;
static lv_obj_t *s_bar_fill;
static lv_timer_t *s_box_timer;
static uint32_t s_seq;
static uint32_t s_box_ms;
static uint32_t s_box_t0;
static lv_point_precise_t s_mark_pts[3];
static bool s_homie_widget; /* the homie widget holds Homie's six parts (they sit on the agent screen) */

void ma_face_screen_attach(display_service_session_handle_t session, lv_obj_t *face_screen)
{
    s_session = session;
    s_face_screen = face_screen;
    if (s_mx == NULL) {
        s_mx = xSemaphoreCreateMutex();
    }
}

bool ma_face_screen_shown(void)
{
    return s_pub_shown;
}

void ma_face_screen_show(uint32_t screen_seq, const ma_screen_spec_t *spec)
{
    if (s_mx == NULL || spec == NULL || xSemaphoreTake(s_mx, pdMS_TO_TICKS(50)) != pdTRUE) {
        return;
    }
    s_pend_spec = *spec;
    s_pend.show = true;
    s_pend.show_seq = screen_seq;
    s_pend.box = false; /* a box start belongs to the screen it follows */
    s_pend.hide = false;
    s_pub_seq = screen_seq;
    s_pub_shown = true;
    xSemaphoreGive(s_mx);
}

void ma_face_screen_box_start(uint32_t screen_seq, uint32_t box_ms)
{
    if (s_mx == NULL || xSemaphoreTake(s_mx, pdMS_TO_TICKS(50)) != pdTRUE) {
        return;
    }
    s_pend.box = true;
    s_pend.box_seq = screen_seq;
    s_pend.box_ms = box_ms;
    xSemaphoreGive(s_mx);
}

void ma_face_screen_hide(uint32_t screen_seq)
{
    if (s_mx == NULL || xSemaphoreTake(s_mx, pdMS_TO_TICKS(50)) != pdTRUE) {
        return;
    }
    if (s_pend.show && s_pend.show_seq == screen_seq) {
        s_pend.show = false; /* never drawn */
        s_pend.box = false;
    } else {
        s_pend.hide = true;
        s_pend.hide_seq = screen_seq;
    }
    if (screen_seq == s_pub_seq) {
        s_pub_shown = false;
    }
    xSemaphoreGive(s_mx);
}

/* ---- building (LVGL task, session lock held by the tick) ---- */

static lv_obj_t *make_label(lv_obj_t *parent, const lv_font_t *font, uint32_t rgb, int32_t x, int32_t y, int32_t w,
                            int32_t h, lv_text_align_t align, const char *text)
{
    lv_obj_t *l = lv_label_create(parent);
    if (l == NULL) {
        return NULL;
    }
    lv_obj_remove_flag(l, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_label_set_long_mode(l, LV_LABEL_LONG_DOT); /* fixed box, dot-truncated, never scrolls */
    lv_obj_set_pos(l, x, y);
    lv_obj_set_size(l, w, h);
    lv_obj_set_style_text_font(l, font, 0);
    lv_obj_set_style_text_color(l, lv_color_hex(rgb), 0);
    lv_obj_set_style_text_align(l, align, 0);
    lv_label_set_text(l, text);
    return l;
}

static lv_obj_t *make_box(lv_obj_t *parent, int32_t x, int32_t y, int32_t w, int32_t h, int32_t r, uint32_t rgb)
{
    lv_obj_t *o = lv_obj_create(parent);
    if (o == NULL) {
        return NULL;
    }
    lv_obj_remove_style_all(o);
    lv_obj_remove_flag(o, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_pos(o, x, y);
    lv_obj_set_size(o, w, h);
    lv_obj_set_style_radius(o, r, 0);
    lv_obj_set_style_bg_color(o, lv_color_hex(rgb), 0);
    lv_obj_set_style_bg_opa(o, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(o, 0, 0);
    lv_obj_set_style_shadow_width(o, 0, 0);
    return o;
}

/* D-25: the Homie mark, six static objects from the shared geometry; no animation, no re-parenting. */
static void build_mark(lv_obj_t *scr)
{
    ma_face_homie_geom_t g;
    ma_face_homie_geom(MA_FACE_HOMIE_GEOM_MARK, &g);
    const int32_t ox = MA_FACE_MARK_X;
    const int32_t oy = MA_FACE_MARK_Y;
    (void)make_box(scr, ox + g.chimney.x, oy + g.chimney.y, g.chimney.w, g.chimney.h, g.chimney.r, COLOR_MARK);
    lv_obj_t *roof = lv_line_create(scr);
    if (roof != NULL) {
        for (int i = 0; i < 3; i++) {
            s_mark_pts[i].x = g.roof[i][0];
            s_mark_pts[i].y = g.roof[i][1];
        }
        lv_obj_remove_flag(roof, LV_OBJ_FLAG_CLICKABLE | LV_OBJ_FLAG_SCROLLABLE);
        lv_line_set_points(roof, s_mark_pts, 3);
        lv_obj_set_pos(roof, ox, oy);
        lv_obj_set_style_line_width(roof, g.roof_w, 0);
        lv_obj_set_style_line_color(roof, lv_color_hex(COLOR_MARK), 0);
        lv_obj_set_style_line_rounded(roof, true, 0);
    }
    (void)make_box(scr, ox + g.body.x, oy + g.body.y, g.body.w, g.body.h, g.body.r, COLOR_MARK);
    (void)make_box(scr, ox + g.eye_l.x, oy + g.eye_l.y, g.eye_l.w, g.eye_l.h, g.eye_l.r, COLOR_FEATURE);
    (void)make_box(scr, ox + g.eye_r.x, oy + g.eye_r.y, g.eye_r.w, g.eye_r.h, g.eye_r.r, COLOR_FEATURE);
    (void)make_box(scr, ox + g.mouth.x, oy + g.mouth.y, g.mouth.w, g.mouth.h, g.mouth.r, COLOR_FEATURE);
}

/* The common frame of every kind: background, mark, title, footer, expiry bar. */
static void build_frame(lv_obj_t *scr, const ma_screen_spec_t *spec)
{
    lv_obj_remove_flag(scr, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_set_style_bg_color(scr, lv_color_hex(COLOR_BG), 0);
    lv_obj_set_style_bg_opa(scr, LV_OPA_COVER, 0);
    build_mark(scr);
    if (spec->title[0] != '\0') {
        (void)make_label(scr, &lv_font_montserrat_20, COLOR_MUTED, TITLE_X, TITLE_Y, TITLE_W, TITLE_H,
                         LV_TEXT_ALIGN_CENTER, spec->title);
    }
    if (spec->footer[0] != '\0') {
        (void)make_label(scr, &lv_font_montserrat_20, COLOR_MUTED, FOOTER_X, FOOTER_Y, BODY_W, FOOTER_H,
                         LV_TEXT_ALIGN_CENTER, spec->footer);
    }
    (void)make_box(scr, BAR_X, BAR_Y, BAR_W, BAR_H, 2, COLOR_TRACK);
    s_bar_fill = make_box(scr, BAR_X, BAR_Y, BAR_W, BAR_H, 2, COLOR_MARK); /* full until the box starts */
}

static void build_text(lv_obj_t *scr, const ma_screen_spec_t *spec)
{
    const bool big = strlen(spec->text) <= BIG_TEXT_MAX;
    (void)make_label(scr, big ? &lv_font_montserrat_32 : &lv_font_montserrat_24, COLOR_TEXT, BODY_X, BODY_Y, BODY_W,
                     BODY_H, LV_TEXT_ALIGN_LEFT, spec->text);
}

/* ---- list (D-11): up to 6 rows of 44 px, label left, optional value right, a 4 px rule closing each row ---- */

#define ROW_H 44
#define ROW_RULE_H 4
#define ROW_LABEL_Y 6 /* 24 px font, 27 px line */
#define ROW_VALUE_Y 9 /* 20 px font, 22 px line */
#define ROW_GAP 12    /* between the label box and the value */
#define ROW_VALUE_PAD 4 /* the advance table has no kerning: a little room so a value never dots */

static void build_list(lv_obj_t *scr, const ma_screen_spec_t *spec)
{
    if (spec->n_items == 0) {
        (void)make_label(scr, &lv_font_montserrat_24, COLOR_MUTED, BODY_X, BODY_Y + (BODY_H - 27) / 2, BODY_W, 27,
                         LV_TEXT_ALIGN_CENTER, "Nothing to show");
        return;
    }
    const uint32_t n = spec->n_items < MA_SCR_LIST_ITEMS ? spec->n_items : MA_SCR_LIST_ITEMS;
    for (uint32_t i = 0; i < n; i++) {
        const ma_scr_item_t *it = &spec->items[i];
        const int32_t y = BODY_Y + (int32_t)i * ROW_H;
        int32_t label_w = BODY_W;
        if (it->value[0] != '\0') {
            const int32_t vw = (int32_t)ma_face_text_px(20, it->value) + ROW_VALUE_PAD;
            label_w = BODY_W - vw - ROW_GAP;
            (void)make_label(scr, &lv_font_montserrat_20, COLOR_MUTED, BODY_X + BODY_W - vw, y + ROW_VALUE_Y, vw, 22,
                             LV_TEXT_ALIGN_RIGHT, it->value);
        }
        (void)make_label(scr, &lv_font_montserrat_24, COLOR_TEXT, BODY_X, y + ROW_LABEL_Y, label_w, 27,
                         LV_TEXT_ALIGN_LEFT, it->label);
        (void)make_box(scr, BODY_X, y + ROW_H - ROW_RULE_H, BODY_W, ROW_RULE_H, 0, COLOR_TRACK);
    }
}

/* ---- number (D-11): a 240 x 240 gauge, the value inside it, unit and label ---- */

#define GAUGE_X 120
#define GAUGE_Y 112
#define GAUGE_D 240
#define GAUGE_STROKE 20
#define GAUGE_STEPS 1000 /* the arc's own range: fine enough that a fraction never rounds to a visible jump */
#define NUM_INNER_W 200  /* the arc's inside: 240 less two 20 px strokes */
#define NUM_VALUE_CY 232
#define NUM_UNIT_Y 262
#define NUM_LABEL_Y 360

static void build_number(lv_obj_t *scr, const ma_screen_spec_t *spec)
{
    if (spec->has_range) {
        lv_obj_t *arc = lv_arc_create(scr);
        if (arc != NULL) {
            lv_obj_remove_style_all(arc);
            lv_obj_remove_style(arc, NULL, LV_PART_KNOB); /* no knob: the gauge shows, it is never set by touch */
            lv_obj_remove_flag(arc, LV_OBJ_FLAG_CLICKABLE | LV_OBJ_FLAG_SCROLLABLE);
            lv_obj_set_pos(arc, GAUGE_X, GAUGE_Y);
            lv_obj_set_size(arc, GAUGE_D, GAUGE_D);
            lv_arc_set_rotation(arc, 135); /* 270 degrees open at the bottom */
            lv_arc_set_bg_angles(arc, 0, 270);
            lv_arc_set_range(arc, 0, GAUGE_STEPS);
            double f = spec->has_value ? (spec->value - spec->min) / (spec->max - spec->min) : 0.0;
            if (!(f > 0.0)) { /* also catches NaN */
                f = 0.0;
            } else if (f > 1.0) {
                f = 1.0;
            }
            lv_arc_set_value(arc, (int32_t)(f * GAUGE_STEPS + 0.5));
            lv_obj_set_style_arc_width(arc, GAUGE_STROKE, LV_PART_MAIN);
            lv_obj_set_style_arc_color(arc, lv_color_hex(COLOR_TRACK), LV_PART_MAIN);
            lv_obj_set_style_arc_width(arc, GAUGE_STROKE, LV_PART_INDICATOR);
            lv_obj_set_style_arc_color(arc, lv_color_hex(COLOR_MARK), LV_PART_INDICATOR);
        }
    }
    char buf[24];
    if (spec->has_value) {
        (void)ma_screen_fmt_number(spec->value, buf, sizeof buf);
    } else {
        strcpy(buf, "--");
    }
    char clean[24];
    (void)ma_face_sanitize(buf, clean, sizeof clean);
    const bool big = (int32_t)ma_face_text_px(32, clean) <= NUM_INNER_W;
    const int32_t vh = big ? 35 : 27;
    (void)make_label(scr, big ? &lv_font_montserrat_32 : &lv_font_montserrat_24, COLOR_TEXT,
                     GAUGE_X + (GAUGE_D - NUM_INNER_W) / 2, NUM_VALUE_CY - vh / 2, NUM_INNER_W, vh,
                     LV_TEXT_ALIGN_CENTER, clean);
    if (spec->unit[0] != '\0') {
        (void)make_label(scr, &lv_font_montserrat_20, COLOR_MUTED, GAUGE_X + (GAUGE_D - NUM_INNER_W) / 2, NUM_UNIT_Y,
                         NUM_INNER_W, 22, LV_TEXT_ALIGN_CENTER, spec->unit);
    }
    if (spec->label[0] != '\0') {
        (void)make_label(scr, &lv_font_montserrat_24, COLOR_TEXT, BODY_X, NUM_LABEL_Y, BODY_W, 28, LV_TEXT_ALIGN_CENTER,
                         spec->label);
    }
}

/* ---- chart (D-11): one line of 2..24 points in x 120..432, y 112..336, axis labels at the side ---- */

#define CHART_X 120
#define CHART_Y 112
#define CHART_W 312
#define CHART_H 224
#define CHART_PAD_V 11 /* the plot's top and bottom edge sit at the middle of the 22 px axis labels */
#define CHART_PAD_H 6
#define CHART_STEPS 1000
#define AXIS_X 48
#define AXIS_W 64
#define AXIS_H 22
#define CHART_CAPTION_Y 352
#define RULE_H 2

static void build_chart(lv_obj_t *scr, const ma_screen_spec_t *spec)
{
    if (spec->n_points < 2) {
        (void)make_label(scr, &lv_font_montserrat_24, COLOR_MUTED, CHART_X, CHART_Y + (CHART_H - 27) / 2, CHART_W, 27,
                         LV_TEXT_ALIGN_CENTER, "No data");
        return;
    }
    const uint32_t n = spec->n_points < MA_SCR_CHART_POINTS ? spec->n_points : MA_SCR_CHART_POINTS;
    double lo = spec->points[0];
    double hi = spec->points[0];
    for (uint32_t i = 1; i < n; i++) {
        if (spec->points[i] < lo) {
            lo = spec->points[i];
        }
        if (spec->points[i] > hi) {
            hi = spec->points[i];
        }
    }
    const int32_t top = CHART_Y + CHART_PAD_V;               /* centre of the top rule and the max label */
    const int32_t bottom = CHART_Y + CHART_H - CHART_PAD_V;  /* centre of the bottom rule and the min label */
    const int32_t mid = (top + bottom) / 2;
    const int32_t rule_x = CHART_X;
    (void)make_box(scr, rule_x, top - RULE_H / 2, CHART_W, RULE_H, 0, COLOR_TRACK);
    (void)make_box(scr, rule_x, mid - RULE_H / 2, CHART_W, RULE_H, 0, COLOR_TRACK);
    (void)make_box(scr, rule_x, bottom - RULE_H / 2, CHART_W, RULE_H, 0, COLOR_TRACK);

    lv_obj_t *chart = lv_chart_create(scr);
    if (chart != NULL) {
        lv_obj_remove_style_all(chart);
        lv_obj_remove_flag(chart, LV_OBJ_FLAG_CLICKABLE | LV_OBJ_FLAG_SCROLLABLE);
        lv_obj_set_pos(chart, CHART_X, CHART_Y);
        lv_obj_set_size(chart, CHART_W, CHART_H);
        lv_obj_set_style_pad_top(chart, CHART_PAD_V, 0);
        lv_obj_set_style_pad_bottom(chart, CHART_PAD_V, 0);
        lv_obj_set_style_pad_left(chart, CHART_PAD_H, 0);
        lv_obj_set_style_pad_right(chart, CHART_PAD_H, 0);
        lv_chart_set_type(chart, LV_CHART_TYPE_LINE);
        lv_chart_set_div_line_count(chart, 0, 0); /* the three rules are drawn above, exactly */
        lv_chart_set_point_count(chart, n);
        lv_chart_set_axis_range(chart, LV_CHART_AXIS_PRIMARY_Y, 0, CHART_STEPS);
        lv_obj_set_style_width(chart, 0, LV_PART_INDICATOR); /* point markers off */
        lv_obj_set_style_height(chart, 0, LV_PART_INDICATOR);
        lv_obj_set_style_line_width(chart, 4, LV_PART_ITEMS);
        lv_obj_set_style_line_color(chart, lv_color_hex(COLOR_MARK), LV_PART_ITEMS);
        lv_obj_set_style_line_rounded(chart, true, LV_PART_ITEMS);
        lv_chart_series_t *ser = lv_chart_add_series(chart, lv_color_hex(COLOR_MARK), LV_CHART_AXIS_PRIMARY_Y);
        if (ser != NULL) {
            int32_t vals[MA_SCR_CHART_POINTS];
            for (uint32_t i = 0; i < n; i++) {
                const double f = hi > lo ? (spec->points[i] - lo) / (hi - lo) : 0.5; /* a flat series draws mid-plot */
                vals[i] = (int32_t)(f * CHART_STEPS + 0.5);
            }
            lv_chart_set_series_values(chart, ser, vals, n);
        }
    }
    char buf[MA_SCR_AXIS_MAX + 4];
    (void)ma_screen_fmt_axis(hi, buf, sizeof buf);
    (void)make_label(scr, &lv_font_montserrat_20, COLOR_MUTED, AXIS_X, top - AXIS_H / 2, AXIS_W, AXIS_H,
                     LV_TEXT_ALIGN_RIGHT, buf);
    (void)ma_screen_fmt_axis(lo, buf, sizeof buf);
    (void)make_label(scr, &lv_font_montserrat_20, COLOR_MUTED, AXIS_X, bottom - AXIS_H / 2, AXIS_W, AXIS_H,
                     LV_TEXT_ALIGN_RIGHT, buf);
    if (spec->label[0] != '\0') {
        (void)make_label(scr, &lv_font_montserrat_24, COLOR_TEXT, BODY_X, CHART_CAPTION_Y, BODY_W, 28,
                         LV_TEXT_ALIGN_CENTER, spec->label);
    }
}

/* ---- homie (D-09, D-25): the face's Homie on the agent screen, idle blink only, with a caption ---- */

#define HOMIE_X 160
#define HOMIE_Y 120
#define HOMIE_CAPTION_Y 288
#define HOMIE_CAPTION_H 84 /* three 24 px lines */

bool ma_face_screen_homie_active(void)
{
    return s_homie_widget;
}

/* Give Homie's six parts back to the face screen. Must run before the agent screen is deleted, or they go with it. */
static void release_homie(void)
{
    if (!s_homie_widget) {
        return;
    }
    s_homie_widget = false;
    ma_face_homie_hide(); /* moves the parts back to the face screen first */
    ma_face_homie_restore(); /* and back on the face if an answer still wants it there */
}

static void build_homie(lv_obj_t *scr, const ma_screen_spec_t *spec)
{
    /* the static mark of build_frame stays in the title row; this is the full-size Homie */
    if (ma_face_homie_show(scr, HOMIE_X, HOMIE_Y, MA_FACE_HOMIE_SCREEN)) {
        s_homie_widget = true;
    }
    if (spec->caption[0] != '\0') {
        (void)make_label(scr, &lv_font_montserrat_24, COLOR_TEXT, BODY_X, HOMIE_CAPTION_Y, BODY_W, HOMIE_CAPTION_H,
                         LV_TEXT_ALIGN_CENTER, spec->caption);
    }
}

static void box_tick_cb(lv_timer_t *t)
{
    (void)t;
    if (s_bar_fill == NULL || s_box_ms == 0) {
        return;
    }
    const uint32_t el = lv_tick_elaps(s_box_t0);
    int32_t w = 0;
    if (el < s_box_ms) {
        w = (int32_t)(((uint64_t)BAR_W * (s_box_ms - el)) / s_box_ms);
    }
    lv_obj_set_width(s_bar_fill, w);
}

static void destroy_screen(void)
{
    if (s_box_timer != NULL) {
        lv_timer_delete(s_box_timer);
        s_box_timer = NULL;
    }
    if (s_scr == NULL) {
        return;
    }
    if (s_face_screen != NULL && s_session != NULL) {
        (void)display_service_session_load_screen_locked(s_session, s_face_screen); /* back to the face, no fade */
    }
    release_homie(); /* before the delete: Homie's parts must not go with the screen */
    lv_obj_delete(s_scr);
    s_scr = NULL;
    s_bar_fill = NULL;
    s_box_ms = 0;
    ma_mem_mark("scr.hide"); /* the screen is deleted, never cached: the delta to the show mark is its cost */
}

static void apply_show(uint32_t seq)
{
    destroy_screen(); /* a request while a screen shows replaces it */
    lv_obj_t *scr = lv_obj_create(NULL);
    if (scr == NULL) {
        ESP_LOGW(TAG, "agent screen: no memory");
        return;
    }
    build_frame(scr, &s_spec);
    switch (s_spec.kind) {
    case MA_SCR_LIST:
        build_list(scr, &s_spec);
        break;
    case MA_SCR_NUMBER:
        build_number(scr, &s_spec);
        break;
    case MA_SCR_CHART:
        build_chart(scr, &s_spec);
        break;
    case MA_SCR_HOMIE:
        build_homie(scr, &s_spec);
        break;
    case MA_SCR_TEXT:
    default:
        build_text(scr, &s_spec);
        break;
    }
    s_scr = scr;
    s_seq = seq;
    if (s_session == NULL || display_service_session_load_screen_locked(s_session, scr) != ESP_OK) {
        ESP_LOGW(TAG, "agent screen: load failed");
        release_homie();
        lv_obj_delete(scr);
        s_scr = NULL;
        s_bar_fill = NULL;
        return;
    }
    ma_mem_mark("scr.show");
}

static void apply_box(uint32_t box_ms)
{
    if (s_scr == NULL || box_ms == 0) {
        return;
    }
    s_box_ms = box_ms;
    s_box_t0 = lv_tick_get();
    if (s_box_timer != NULL) {
        lv_timer_delete(s_box_timer);
    }
    s_box_timer = lv_timer_create(box_tick_cb, 1000, NULL); /* the bar steps once per second */
}

void ma_face_screen_tick(uint32_t now)
{
    (void)now;
    if (s_mx == NULL || xSemaphoreTake(s_mx, 0) != pdTRUE) {
        return;
    }
    const bool hide = s_pend.hide;
    const uint32_t hide_seq = s_pend.hide_seq;
    const bool show = s_pend.show;
    const uint32_t show_seq = s_pend.show_seq;
    const bool box = s_pend.box;
    const uint32_t box_seq = s_pend.box_seq;
    const uint32_t box_ms = s_pend.box_ms;
    if (show) {
        s_spec = s_pend_spec;
    }
    memset(&s_pend, 0, sizeof s_pend);
    xSemaphoreGive(s_mx);

    if (hide && s_scr != NULL && hide_seq == s_seq) {
        destroy_screen();
    }
    if (show) {
        apply_show(show_seq);
    }
    if (box && s_scr != NULL && box_seq == s_seq) {
        apply_box(box_ms);
    }
}
