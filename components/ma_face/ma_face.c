/*
 * ma_face: the product face. An exclusive LVGL session showing the seven states (UI-SPEC "Face
 * States, Animation and Motion"), the last turn's caption, the state / error line and the
 * provisioning hint. Eye geometry lives in ma_face_anim.c, the microphone icon in ma_face_icons.c.
 *
 * Threading: every LVGL call is made on the LVGL task (the 16 ms lv_timer below, lv_anim callbacks)
 * or under display_service_session_lock(). Other tasks only call ma_face_set_view(), which merges
 * into a mutex-protected newest view; the Wi-Fi listener writes its own small snapshot under the
 * same mutex. Nothing here aborts the boot: failures are logged with esp_err_to_name and returned
 * (T-02-09). All text drawn passes through ma_face_sanitize (T-02-23); no object is created per
 * message. Phase 3 adds three labels (the who-answered badge and two tool-line slots); every caption
 * row position comes from ma_face_layout and every tool string from ma_face_tool_line, never from
 * the model's reply text (T-03-25, T-03-26).
 */
#include <stdbool.h>
#include <string.h>

#include "esp_err.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"

#include "display_service.h"
#include "lvgl.h"
#include "ma_face.h"
#include "ma_face_internal.h"
#include "ma_memprobe.h"
#include "wifi_manager.h"

static const char *TAG = "ma_face";

#define EYE_W 96
#define EYE_H 120
#define EYE_RADIUS 48
#define EYE_LEFT_X 96
#define EYE_RIGHT_X 288
#define EYE_CENTRE_Y 176

#define CAP_X 48
#define CAP_W 384
#define LINE_Y_DISCONNECTED 296 /* state line: 24 px, at most 2 lines */
#define LINE_Y_ERROR 348 /* equals ma_face_layout(P).line_y */
#define LINE_H 56
#define HINT_Y 360
#define HINT_H 44
#define MIC_X 212 /* mic-off icon: 56 x 56 at x 212, y 232 */
#define MIC_Y 232
#define MIC_SIZE 56

/* Only this much of a caption can be seen in its box, so only this much goes into the label. */
#define REQ_SHOWN_MAX 160
#define RESP_SHOWN_MAX 256

#define TICK_MS 16
#define ERROR_HOLD_MS 5000
#define CAPTION_HOLD_MS 4000
#define CAPTION_HOLD_TOOLS_MS 6000 /* a turn with at least one tool line is held longer */
#define BADGE_FADE_MS 160
#define BADGE_FADE_HA_MS 100 /* the HA badge arrives with the response text */
#define TOOL_FADE_MS 160
#define TOOL_TXT_MAX 40
#define COLOR_AGENT 0xB69CFF
#define COLOR_BAD 0xFF6B6B
#define COLOR_MUTED_TEXT 0x8A97A0
#define FPS_WINDOW_MS 10000
#define HOMIE_X 160 /* Homie box 160 x 144 at x 160..320, y 104..248 (replaces the eyes) */
#define HOMIE_Y 104

typedef struct {
    ma_link_t link;
    ma_face_turn_t turn;
    bool muted;
    int error_id;
    uint32_t turn_id;
    bool clear_caption;
    bool blink_icon;
    ma_face_net_t net;
    char request[REQ_SHOWN_MAX];
    char response[RESP_SHOWN_MAX];
    int answerer;                          /* ma_face_answerer_t */
    bool prompt_n;                         /* an announcement or HA question: Layout N, request = label, response = text */
    bool handoff;
    uint8_t tool_slots;                    /* 0..2 rows in use */
    int tool_kind[2];                      /* colour only: blocked and failed are red */
    char tool_txt[2][TOOL_TXT_MAX];        /* composed by ma_face_tool_line / ma_face_tool_overflow */
    char ap_ssid[33];
    char ap_ip[16];
} apply_t;

static display_service_session_handle_t s_session;
static bool s_ready;

/* shared with other tasks, guarded by s_mutex */
static SemaphoreHandle_t s_mutex;
static ma_face_view_t s_latest; /* newest accepted view */
static ma_face_net_t s_net;
static char s_ap_ssid[33];
static char s_ap_ip[16];
static bool s_dirty;
static ma_face_cbs_t s_cbs;
static int s_pend_volume = -1; /* set by ma_face_set_volume, -1 = none */
static int s_pend_muted = -1;  /* set by ma_face_set_muted, -1 = none */
static ma_face_timers_t s_timers_shared; /* newest timer snapshot (plan 04-12), guarded by s_mutex */
static bool s_timers_dirty;
static bool s_pend_close_card;           /* ma_face_close_card, guarded by s_mutex */
static int s_pend_dot = -1;              /* ma_face_set_camera_dot: -1 none, 0 closed, 1 open */
static int s_pend_stage = -1;            /* ma_face_set_stage: -1 none, else ma_face_stage_t */
static bool s_pend_look;                 /* ma_face_look_up */
static int s_pend_consent = -1;          /* ma_face_consent_set: -1 none, 0 close, 1 open (plan 05-08) */
static volatile ma_face_stage_t s_stage_pub = MA_FACE_STAGE_ACTIVE;

/* touch events: single producer (the display_service touch observer), single consumer (the tick) */
static ma_touch_rec_t s_rec;
static volatile int16_t s_evx[8]; /* where the finger landed, per queued event */
static volatile int16_t s_evy[8];
static volatile uint8_t s_evq[8];
static volatile uint8_t s_evq_w;
static volatile uint8_t s_evq_r;
/* MATOUCH counters (R1 diagnosis): touch-downs seen by the observer, events queued, queue full,
 * taps processed, taps forwarded to the hub, taps not forwarded (by reason) */
#if CONFIG_MA_TOUCH_TRACE /* bench builds only (D-15): release builds carry no touch tracing */
static volatile uint32_t s_tch_downs, s_tch_events, s_tch_evq_full;
static uint32_t s_tch_taps, s_tch_fwd, s_tch_card, s_tch_chip, s_tch_ignored, s_tch_log_sum;
static uint8_t s_tch_last_state, s_tch_last_stage;
#define TCH(stmt) do { stmt; } while (0)
#else
#define TCH(stmt) ((void)0)
#endif

/* LVGL task only */
static lv_obj_t *s_eye[2];
static lv_obj_t *s_req;
static lv_obj_t *s_resp;
static lv_obj_t *s_line;
static lv_obj_t *s_hint;
static lv_obj_t *s_badge;   /* who answered */
static lv_obj_t *s_tool[2]; /* tool slots A and B */
static ma_face_icon_t s_icon;
static lv_timer_t *s_tick;
static lv_obj_t *s_screen;
static bool s_homie_on;       /* Homie shows instead of the eyes */
static ma_face_homie_mode_t s_homie_mode;
static uint32_t s_homie_off_turn; /* a turn that ended in an error shows no Homie again */
static bool s_homie_off_valid;
static apply_t s_cur;
static ma_face_timers_t s_timers_cur; /* the snapshot the tick last took (ring lines, ringing flag) */
static bool s_line_ring;  /* the state line holds the ring name (32 px) */
static bool s_hint_ring;  /* the hint label holds the ring hint (24 px, y 340) */
static ma_face_stage_t s_stage = MA_FACE_STAGE_ACTIVE; /* the stage rendered so far */
static bool s_face_paused;    /* the eyes are paused for a dark stage */
static ma_face_state_t s_state = MA_FACE_DISCONNECTED;
static bool s_state_valid;
static uint32_t s_error_until_ms;
static int s_err_id;
static uint32_t s_err_turn;

/* caption controller */
static char s_pend_req[REQ_SHOWN_MAX];
static char s_pend_resp[RESP_SHOWN_MAX];
static bool s_pend;           /* texts waiting for the clear fade to finish */
static bool s_cap_visible;    /* the labels hold text */
static bool s_cap_allowed;    /* captions are shown in the current state */
static bool s_cap_cancelled;  /* this turn was cancelled: ignore its text */
static uint32_t s_cap_turn_id;
static bool s_hold_armed;
static uint32_t s_hold_deadline_ms;
static bool s_blink_after;

/* who answered and the tool lines (LVGL task only) */
static bool s_decor_ok;       /* this turn may still show a badge and tool lines (not failed, not faded away) */
static bool s_decor_dirty;    /* re-evaluate the badge and rows on the next tick */
static bool s_badge_on;
static int s_badge_ans;
static unsigned s_tool_n;     /* tool rows shown, 0..2 */
static bool s_tools_frozen;   /* the response is visible: the rows stay as they are */
static uint32_t s_layout_key = UINT32_MAX;

/* frame counter */
static uint32_t s_frames;
static uint32_t s_win_start_ms;
static uint32_t s_win_frames;
static uint32_t s_win_anim_ms;
static uint32_t s_win_peak_anims;

/* ---- shared state with other tasks ---- */

esp_err_t ma_face_set_view(const ma_face_view_t *v)
{
    if (v == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    if (s_mutex == NULL) {
        return ESP_ERR_INVALID_STATE;
    }
    if (xSemaphoreTake(s_mutex, pdMS_TO_TICKS(100)) != pdTRUE) {
        return ESP_ERR_TIMEOUT;
    }
    bool kept = ma_face_view_merge(&s_latest, v);
    if (kept) {
        s_dirty = true;
    }
    xSemaphoreGive(s_mutex);
    return kept ? ESP_OK : ESP_ERR_INVALID_VERSION;
}

void ma_face_set_callbacks(const ma_face_cbs_t *cbs)
{
    if (s_mutex == NULL || xSemaphoreTake(s_mutex, pdMS_TO_TICKS(100)) != pdTRUE) {
        return;
    }
    if (cbs != NULL) {
        s_cbs = *cbs;
    } else {
        memset(&s_cbs, 0, sizeof(s_cbs));
    }
    xSemaphoreGive(s_mutex);
}

void ma_face_set_volume(int pct)
{
    if (s_mutex == NULL || xSemaphoreTake(s_mutex, pdMS_TO_TICKS(100)) != pdTRUE) {
        return;
    }
    s_pend_volume = pct < 0 ? 0 : (pct > 100 ? 100 : pct);
    xSemaphoreGive(s_mutex);
}

void ma_face_set_muted(bool muted)
{
    if (s_mutex == NULL || xSemaphoreTake(s_mutex, pdMS_TO_TICKS(100)) != pdTRUE) {
        return;
    }
    s_pend_muted = muted ? 1 : 0;
    xSemaphoreGive(s_mutex);
}

void ma_face_set_timers(const ma_face_timers_t *t)
{
    if (s_mutex == NULL || xSemaphoreTake(s_mutex, pdMS_TO_TICKS(100)) != pdTRUE) {
        return;
    }
    if (t != NULL) {
        s_timers_shared = *t;
        s_timers_shared.e[0].name[MA_FACE_TIMER_NAME_MAX - 1] = '\0';
        s_timers_shared.e[1].name[MA_FACE_TIMER_NAME_MAX - 1] = '\0';
        s_timers_shared.e[2].name[MA_FACE_TIMER_NAME_MAX - 1] = '\0';
        s_timers_shared.ring_name[MA_FACE_TIMER_NAME_MAX - 1] = '\0';
        if (s_timers_shared.n > 3) {
            s_timers_shared.n = 3;
        }
    } else {
        memset(&s_timers_shared, 0, sizeof(s_timers_shared));
    }
    s_timers_dirty = true;
    xSemaphoreGive(s_mutex);
}

void ma_face_close_card(void)
{
    if (s_mutex == NULL || xSemaphoreTake(s_mutex, pdMS_TO_TICKS(100)) != pdTRUE) {
        return;
    }
    s_pend_close_card = true;
    xSemaphoreGive(s_mutex);
}

bool ma_face_card_open(void)
{
    return ma_face_overlay_card_is_open();
}

void ma_face_consent_set(bool open)
{
    if (s_mutex == NULL || xSemaphoreTake(s_mutex, pdMS_TO_TICKS(100)) != pdTRUE) {
        return;
    }
    s_pend_consent = open ? 1 : 0;
    xSemaphoreGive(s_mutex);
}

bool ma_face_consent_open(void)
{
    return ma_face_overlay_consent_is_open();
}

bool ma_face_set_camera_dot(bool stream_open)
{
    if (s_mutex == NULL || xSemaphoreTake(s_mutex, pdMS_TO_TICKS(100)) != pdTRUE) {
        return false;
    }
    s_pend_dot = stream_open ? 1 : 0;
    xSemaphoreGive(s_mutex);
    return true;
}

void ma_face_set_stage(ma_face_stage_t s)
{
    if (s_mutex == NULL || (unsigned)s > (unsigned)MA_FACE_STAGE_DOT_ONLY ||
        xSemaphoreTake(s_mutex, pdMS_TO_TICKS(100)) != pdTRUE) {
        return;
    }
    s_pend_stage = (int)s;
    xSemaphoreGive(s_mutex);
}

ma_face_stage_t ma_face_stage(void)
{
    return s_stage_pub;
}

void ma_face_look_up(void)
{
    if (s_mutex == NULL || xSemaphoreTake(s_mutex, pdMS_TO_TICKS(100)) != pdTRUE) {
        return;
    }
    s_pend_look = true;
    xSemaphoreGive(s_mutex);
}

/* One-shot requests from other tasks, taken together with the timer snapshot. */
typedef struct {
    bool close_card;
    int dot;   /* -1 none */
    int stage; /* -1 none */
    bool look;
    int consent; /* -1 none, 0 close, 1 open */
} pend_t;

/* LVGL task: the newest timer snapshot, once per change. */
static bool take_timers(ma_face_timers_t *out, pend_t *p)
{
    bool had = false;
    p->close_card = false;
    p->dot = -1;
    p->stage = -1;
    p->look = false;
    p->consent = -1;
    if (xSemaphoreTake(s_mutex, pdMS_TO_TICKS(5)) != pdTRUE) {
        return false;
    }
    p->close_card = s_pend_close_card;
    p->dot = s_pend_dot;
    p->stage = s_pend_stage;
    p->look = s_pend_look;
    p->consent = s_pend_consent;
    s_pend_consent = -1;
    s_pend_close_card = false;
    s_pend_dot = -1;
    s_pend_stage = -1;
    s_pend_look = false;
    if (s_timers_dirty) {
        *out = s_timers_shared;
        s_timers_dirty = false;
        had = true;
    }
    xSemaphoreGive(s_mutex);
    return had;
}

static ma_face_cbs_t get_cbs(void)
{
    ma_face_cbs_t c;
    memset(&c, 0, sizeof(c));
    if (s_mutex != NULL && xSemaphoreTake(s_mutex, pdMS_TO_TICKS(5)) == pdTRUE) {
        c = s_cbs;
        xSemaphoreGive(s_mutex);
    }
    return c;
}

static void fwd_mute(bool muted, void *ctx)
{
    (void)ctx;
    ma_face_cbs_t c = get_cbs();
    if (c.on_mute != NULL) {
        c.on_mute(muted, c.ctx);
    }
}

static void fwd_volume(int pct, bool final, void *ctx)
{
    (void)ctx;
    ma_face_cbs_t c = get_cbs();
    if (c.on_volume != NULL) {
        c.on_volume(pct, final, c.ctx);
    }
}

static void wifi_event_cb(const wifi_manager_event_t *e, void *ctx)
{
    (void)ctx;
    if (e == NULL || s_mutex == NULL ||
        xSemaphoreTake(s_mutex, pdMS_TO_TICKS(50)) != pdTRUE) {
        return;
    }
    s_net.sta_connected = e->sta_connected;
    s_net.sta_configured = e->sta_configured;
    s_net.ap_active = e->ap_active;
    if (e->sta_connected) {
        s_net.ever_connected = true;
    }
    strlcpy(s_ap_ssid, e->ap_ssid, sizeof(s_ap_ssid));
    strlcpy(s_ap_ip, e->ap_ip, sizeof(s_ap_ip));
    s_dirty = true;
    xSemaphoreGive(s_mutex);
}

/* The two tool rows of a view: one call uses slot A, two use A and B, three or more put "+N earlier"
 * in A and the latest call in B. The strings are composed here (sanitised, cut, glyph added). */
static void compose_tools(apply_t *out, const ma_face_view_t *v)
{
    const unsigned n = v->tool_count;
    out->tool_txt[0][0] = '\0';
    out->tool_txt[1][0] = '\0';
    out->tool_kind[0] = MA_FACE_TOOL_READ;
    out->tool_kind[1] = MA_FACE_TOOL_READ;
    out->tool_slots = (uint8_t)ma_face_tool_slots(n);
    if (n == 0) {
        return;
    }
    if (n >= 3) {
        (void)ma_face_tool_overflow(n, out->tool_txt[0], sizeof(out->tool_txt[0]));
    } else {
        out->tool_kind[0] = v->tool_a_kind;
        (void)ma_face_tool_line(v->tool_a_kind, v->tool_a_name, v->tool_a_outcome, out->tool_txt[0],
                                sizeof(out->tool_txt[0]));
    }
    if (n >= 2) {
        out->tool_kind[1] = v->tool_b_kind;
        (void)ma_face_tool_line(v->tool_b_kind, v->tool_b_name, v->tool_b_outcome, out->tool_txt[1],
                                sizeof(out->tool_txt[1]));
    }
}

/* Copy the newest view and Wi-Fi snapshot out when either changed; consumes the one-shot flags. */
static bool take_dirty(apply_t *out, int *volume, int *muted)
{
    bool had = false;
    *volume = -1;
    *muted = -1;
    if (xSemaphoreTake(s_mutex, pdMS_TO_TICKS(5)) != pdTRUE) {
        return false;
    }
    *volume = s_pend_volume;
    *muted = s_pend_muted;
    s_pend_volume = -1;
    s_pend_muted = -1;
    if (s_dirty) {
        out->link = s_latest.link;
        out->turn = s_latest.turn;
        out->muted = s_latest.muted;
        out->error_id = s_latest.error_id;
        out->turn_id = s_latest.turn_id;
        out->clear_caption = s_latest.clear_caption;
        out->blink_icon = s_latest.blink_mic_icon;
        out->net = s_net;
        out->answerer = s_latest.answerer;
        out->handoff = s_latest.handoff;
        compose_tools(out, &s_latest);
        strlcpy(out->request, s_latest.request_text, sizeof(out->request));
        strlcpy(out->response, s_latest.response_text, sizeof(out->response));
        ma_face_prompt_layout_t pl;
        out->prompt_n = ma_face_prompt_layout(&s_latest, &pl) && pl.kind == MA_FACE_LAYOUT_N;
        if (out->prompt_n) {
            /* HA-05, HA-06: the caption rows hold the label and the text; a question that has its
             * transcript is an ordinary turn (Layout H) and is not rewritten here */
            strlcpy(out->request, pl.label, sizeof(out->request));
            strlcpy(out->response, pl.show_text ? s_latest.prompt_text : "", sizeof(out->response));
        }
        strlcpy(out->ap_ssid, s_ap_ssid, sizeof(out->ap_ssid));
        strlcpy(out->ap_ip, s_ap_ip, sizeof(out->ap_ip));
        s_latest.clear_caption = false;
        s_latest.blink_mic_icon = false;
        s_dirty = false;
        had = true;
    }
    xSemaphoreGive(s_mutex);
    return had;
}

/* ---- small LVGL helpers ---- */

static void set_text_if_changed(lv_obj_t *label, const char *text)
{
    const char *now = lv_label_get_text(label);
    if (now == NULL || strcmp(now, text) != 0) {
        lv_label_set_text(label, text);
    }
}

static void set_shown(lv_obj_t *obj, bool shown)
{
    if (shown) {
        lv_obj_remove_flag(obj, LV_OBJ_FLAG_HIDDEN);
    } else {
        lv_obj_add_flag(obj, LV_OBJ_FLAG_HIDDEN);
    }
}

/* LV_LABEL_LONG_DOT: fixed-size box, dot-truncated, never scrolls (T-02-23). */
static lv_obj_t *make_label(lv_obj_t *screen, const lv_font_t *font, uint32_t rgb, int32_t y,
                            int32_t h)
{
    lv_obj_t *l = lv_label_create(screen);
    if (l == NULL) {
        return NULL;
    }
    lv_obj_remove_flag(l, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_label_set_long_mode(l, LV_LABEL_LONG_DOT);
    lv_obj_set_pos(l, CAP_X, y);
    lv_obj_set_size(l, CAP_W, h);
    lv_obj_set_style_text_font(l, font, 0);
    lv_obj_set_style_text_color(l, lv_color_hex(rgb), 0);
    lv_obj_set_style_text_align(l, LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_text(l, "");
    return l;
}

static lv_obj_t *make_eye(lv_obj_t *screen, int32_t x)
{
    lv_obj_t *eye = lv_obj_create(screen);
    if (eye == NULL) {
        return NULL;
    }
    lv_obj_remove_style_all(eye);
    lv_obj_remove_flag(eye, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_size(eye, EYE_W, EYE_H);
    lv_obj_set_pos(eye, x, EYE_CENTRE_Y - EYE_H / 2);
    lv_obj_set_style_radius(eye, EYE_RADIUS, 0);
    lv_obj_set_style_bg_color(eye, lv_color_hex(0x9DB4C0), 0);
    lv_obj_set_style_bg_opa(eye, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(eye, 0, 0);
    lv_obj_set_style_shadow_width(eye, 0, 0);
    return eye;
}

/* ---- caption controller: last turn only (D-10, UI-02) ---- */

/* Badge and tool lines fade through text and background opacity only: no object opacity layer. */
static void decor_set_opa(int32_t o)
{
    lv_obj_set_style_text_opa(s_badge, (lv_opa_t)o, 0);
    lv_obj_set_style_bg_opa(s_badge, (lv_opa_t)o, 0);
    lv_obj_set_style_text_opa(s_tool[0], (lv_opa_t)o, 0);
    lv_obj_set_style_text_opa(s_tool[1], (lv_opa_t)o, 0);
}

static void cap_set_opa(int32_t o)
{
    lv_obj_set_style_text_opa(s_req, (lv_opa_t)o, 0);
    lv_obj_set_style_text_opa(s_resp, (lv_opa_t)o, 0);
    decor_set_opa(o);
}

static bool decor_shown(void)
{
    return s_badge_on || s_tool_n > 0;
}

static void badge_opa_exec(void *var, int32_t o)
{
    lv_obj_set_style_text_opa((lv_obj_t *)var, (lv_opa_t)o, 0);
    lv_obj_set_style_bg_opa((lv_obj_t *)var, (lv_opa_t)o, 0);
}

static void tool_opa_exec(void *var, int32_t o)
{
    lv_obj_set_style_text_opa((lv_obj_t *)var, (lv_opa_t)o, 0);
}

static void decor_stop_fades(void)
{
    lv_anim_delete(s_badge, badge_opa_exec);
    lv_anim_delete(s_tool[0], tool_opa_exec);
    lv_anim_delete(s_tool[1], tool_opa_exec);
}

static void decor_fade_in(lv_obj_t *obj, lv_anim_exec_xcb_t cb, uint32_t ms)
{
    lv_anim_delete(obj, cb);
    cb(obj, LV_OPA_TRANSP);
    lv_anim_t a;
    lv_anim_init(&a);
    lv_anim_set_var(&a, obj);
    lv_anim_set_exec_cb(&a, cb);
    lv_anim_set_values(&a, LV_OPA_TRANSP, LV_OPA_COVER);
    lv_anim_set_duration(&a, ms);
    lv_anim_set_path_cb(&a, lv_anim_path_linear);
    lv_anim_start(&a);
}

/* Hide the badge and both rows at once and forget them (a fade has already run, or an error or a
 * new turn removes them). Whether this turn may show them again is s_decor_ok, set by the caller. */
static void decor_reset(void)
{
    decor_stop_fades();
    set_shown(s_badge, false);
    set_shown(s_tool[0], false);
    set_shown(s_tool[1], false);
    lv_label_set_text(s_badge, "");
    lv_label_set_text(s_tool[0], "");
    lv_label_set_text(s_tool[1], "");
    decor_set_opa(LV_OPA_COVER);
    s_badge_on = false;
    s_badge_ans = MA_FACE_ANSWER_NONE;
    s_tool_n = 0;
    s_tools_frozen = false;
}

/* The caption zone rows come only from ma_face_layout; moved only when the kind or slots change. */
static void layout_apply(ma_face_layout_kind_t kind, unsigned slots)
{
    const uint32_t key = ((uint32_t)kind << 4) | slots;
    if (key == s_layout_key) {
        return;
    }
    s_layout_key = key;
    ma_face_layout_t l;
    ma_face_layout(kind, slots, &l);
    lv_obj_set_pos(s_req, CAP_X, l.req_y);
    lv_obj_set_height(s_req, l.req_h);
    lv_obj_set_pos(s_resp, CAP_X, l.resp_y);
    lv_obj_set_height(s_resp, l.resp_h);
    if (l.has_badge) {
        lv_obj_align(s_badge, LV_ALIGN_TOP_MID, 0, l.badge_y);
    }
    if (l.tool_slots >= 1) {
        lv_obj_set_y(s_tool[0], l.tool_a_y);
    }
    if (l.tool_slots >= 2) {
        lv_obj_set_y(s_tool[1], l.tool_b_y);
    }
}

static void cap_opa_exec(void *var, int32_t o)
{
    (void)var;
    cap_set_opa(o);
}

static void cap_stop_fade(void)
{
    lv_anim_delete(&s_cap_visible, cap_opa_exec);
}

static void cap_fade_done(lv_anim_t *a)
{
    (void)a;
    lv_label_set_text(s_req, "");
    lv_label_set_text(s_resp, "");
    decor_reset();
    s_cap_visible = false;
    if (!s_pend) {
        s_decor_ok = false; /* the turn is over: later views of it must not bring the badge back */
    } else {
        s_decor_dirty = true;
    }
    if (s_pend) {
        s_pend = false;
        set_text_if_changed(s_req, s_pend_req);
        set_text_if_changed(s_resp, s_pend_resp);
        s_cap_visible = (s_pend_req[0] != '\0' || s_pend_resp[0] != '\0');
    }
    cap_set_opa(LV_OPA_COVER);
}

static void cap_fade(uint32_t ms)
{
    if (!s_cap_visible && !s_pend) {
        return;
    }
    cap_stop_fade();
    decor_stop_fades(); /* the badge and rows fade out with the caption, not in */
    lv_anim_t a;
    lv_anim_init(&a);
    lv_anim_set_var(&a, &s_cap_visible);
    lv_anim_set_exec_cb(&a, cap_opa_exec);
    lv_anim_set_values(&a, LV_OPA_COVER, LV_OPA_TRANSP);
    lv_anim_set_duration(&a, ms);
    lv_anim_set_path_cb(&a, lv_anim_path_linear);
    lv_anim_set_completed_cb(&a, cap_fade_done);
    lv_anim_start(&a);
}

static void cap_show(const char *req, const char *resp)
{
    cap_stop_fade();
    s_pend = false;
    cap_set_opa(LV_OPA_COVER);
    set_text_if_changed(s_req, req);
    set_text_if_changed(s_resp, resp);
    s_cap_visible = (req[0] != '\0' || resp[0] != '\0' || decor_shown());
}

/* A new turn: the previous caption clears (100 ms fade) before the new request line appears. */
static void cap_replace(const char *req, const char *resp)
{
    if (!s_cap_visible) {
        cap_show(req, resp);
        return;
    }
    strlcpy(s_pend_req, req, sizeof(s_pend_req));
    strlcpy(s_pend_resp, resp, sizeof(s_pend_resp));
    s_pend = true;
    cap_fade(100);
}

static void cap_update(const char *req, const char *resp)
{
    if (s_pend) {
        strlcpy(s_pend_req, req, sizeof(s_pend_req));
        strlcpy(s_pend_resp, resp, sizeof(s_pend_resp));
        return;
    }
    const char *cur_req = lv_label_get_text(s_req);
    const char *cur_resp = lv_label_get_text(s_resp);
    if (strcmp(cur_req, req) != 0 || strcmp(cur_resp, resp) != 0) {
        cap_show(req, resp);
    }
}

/* ---- microphone icon: fade in 160 ms when muted, blink on a rejected press ---- */

static int32_t s_icon_level;

static void icon_exec(void *var, int32_t level)
{
    (void)var;
    s_icon_level = level;
    set_shown(s_icon.box, level > 0);
    ma_face_icon_set_level(&s_icon, level);
}

static void icon_fade(int32_t to, uint32_t ms)
{
    lv_anim_delete(&s_icon_level, icon_exec);
    lv_anim_t a;
    lv_anim_init(&a);
    lv_anim_set_var(&a, &s_icon_level);
    lv_anim_set_exec_cb(&a, icon_exec);
    lv_anim_set_values(&a, s_icon_level, to);
    lv_anim_set_duration(&a, ms);
    lv_anim_set_path_cb(&a, lv_anim_path_ease_out);
    lv_anim_start(&a);
}

static void icon_blink(void)
{
    if (s_state != MA_FACE_MUTED) {
        return;
    }
    /* opacity 100 -> 40 -> 100 over 300 ms */
    lv_anim_delete(&s_icon_level, icon_exec);
    lv_anim_t a;
    lv_anim_init(&a);
    lv_anim_set_var(&a, &s_icon_level);
    lv_anim_set_exec_cb(&a, icon_exec);
    lv_anim_set_values(&a, 255, 102);
    lv_anim_set_duration(&a, 150);
    lv_anim_set_reverse_duration(&a, 150);
    lv_anim_set_path_cb(&a, lv_anim_path_ease_in_out);
    lv_anim_start(&a);
}

/* ---- state line, hint and state entry ---- */

static void line_stop_fade(void);

static void line_opa_exec(void *var, int32_t o)
{
    (void)var;
    lv_obj_set_style_text_opa(s_line, (lv_opa_t)o, 0);
}

static void line_fade_done(lv_anim_t *a)
{
    (void)a;
    set_shown(s_line, false);
    lv_obj_set_style_text_opa(s_line, LV_OPA_COVER, 0);
}

static void line_stop_fade(void)
{
    lv_anim_delete(&s_cur, line_opa_exec);
    lv_obj_set_style_text_opa(s_line, LV_OPA_COVER, 0);
}

static void line_fade_out(uint32_t ms)
{
    lv_anim_delete(&s_cur, line_opa_exec);
    lv_anim_t a;
    lv_anim_init(&a);
    lv_anim_set_var(&a, &s_cur);
    lv_anim_set_exec_cb(&a, line_opa_exec);
    lv_anim_set_values(&a, LV_OPA_COVER, LV_OPA_TRANSP);
    lv_anim_set_duration(&a, ms);
    lv_anim_set_path_cb(&a, lv_anim_path_linear);
    lv_anim_set_completed_cb(&a, line_fade_done);
    lv_anim_start(&a);
}

static ma_link_t effective_link(const apply_t *a)
{
    return ma_face_effective_link(&a->net, a->link);
}

/* The state line (D-12) and the PR-02 hint for the current state. */
static void update_lines(ma_face_state_t st, const apply_t *a)
{
    char l1[96];
    char l2[96];
    bool show_line = false;
    bool show_hint = false;

    if (st == MA_FACE_DISCONNECTED) {
        ma_link_t link = effective_link(a);
        if (link == MA_LINK_PROVISIONING) {
            ma_face_provision_lines(a->ap_ssid, a->ap_ip, l1, sizeof(l1), l2, sizeof(l2));
            set_text_if_changed(s_line, l1);
            set_text_if_changed(s_hint, l2);
            show_hint = true;
        } else {
            const char *copy = ma_face_link_copy(link, a->net.ever_connected);
            set_text_if_changed(s_line, copy != NULL ? copy : "");
        }
        lv_obj_set_y(s_line, LINE_Y_DISCONNECTED);
        show_line = true;
    } else if (st == MA_FACE_ERROR) {
        const char *copy = ma_face_error_copy(a->error_id);
        set_text_if_changed(s_line, copy != NULL ? copy : "");
        lv_obj_set_y(s_line, LINE_Y_ERROR);
        show_line = true;
    }
    if (show_line) {
        if (s_line_ring) { /* the ring name left it at 32 px */
            lv_obj_set_style_text_font(s_line, &lv_font_montserrat_24, 0);
            lv_obj_set_height(s_line, LINE_H);
            s_line_ring = false;
        }
        line_stop_fade();
        set_shown(s_line, true);
    } else if (lv_anim_get(&s_cur, line_opa_exec) == NULL) {
        /* leaving the error state fades its reason over 400 ms (enter_state); anything else just goes */
        set_shown(s_line, false);
    }
    if (show_hint && s_hint_ring) {
        lv_obj_set_style_text_font(s_hint, &lv_font_montserrat_20, 0);
        lv_obj_set_pos(s_hint, CAP_X, HINT_Y);
        lv_obj_set_height(s_hint, HINT_H);
        s_hint_ring = false;
    }
    set_shown(s_hint, show_hint);
}

static bool turn_running(ma_face_state_t st)
{
    return st == MA_FACE_LISTENING || st == MA_FACE_THINKING || st == MA_FACE_THINKING_AGENT ||
           st == MA_FACE_SPEAKING;
}

/* ---- the ring view (D-07, D-08): the caption labels carry its three lines, no object is added ---- */

#define RING_LINE_Y 296
#define RING_LINE_H 35
#define RING_HINT_Y 340
#define RING_HINT_H 27
#define RING_MORE_Y 376

/* The ring takes the face over at once: the caption of an earlier turn is not faded, it is gone. */
static void ring_enter(uint32_t now)
{
    cap_stop_fade();
    s_pend = false;
    s_hold_armed = false;
    s_decor_ok = false;
    lv_label_set_text(s_req, "");
    lv_label_set_text(s_resp, "");
    decor_reset();
    cap_set_opa(LV_OPA_COVER);
    s_cap_visible = false;
    ma_face_strip_show(false, now);
    ma_face_overlay_card_set(false, now);
}

static void ring_apply(void)
{
    char name[64];
    char more[32];
    ma_face_ring_lines(&s_timers_cur, name, sizeof(name), more, sizeof(more));

    line_stop_fade();
    if (!s_line_ring) {
        lv_obj_set_style_text_font(s_line, &lv_font_montserrat_32, 0);
        lv_obj_set_height(s_line, RING_LINE_H);
        s_line_ring = true;
    }
    lv_obj_set_y(s_line, RING_LINE_Y);
    set_text_if_changed(s_line, name);
    set_shown(s_line, true);

    if (!s_hint_ring) {
        lv_obj_set_style_text_font(s_hint, &lv_font_montserrat_24, 0);
        lv_obj_set_pos(s_hint, CAP_X, RING_HINT_Y);
        lv_obj_set_height(s_hint, RING_HINT_H);
        s_hint_ring = true;
    }
    set_text_if_changed(s_hint, MA_FACE_RING_HINT);
    set_shown(s_hint, true);

    /* "+N more done" borrows the first tool row (20 px, muted grey): shown only when more than one rings */
    lv_obj_set_y(s_tool[0], RING_MORE_Y);
    lv_obj_set_style_text_color(s_tool[0], lv_color_hex(COLOR_MUTED_TEXT), 0);
    lv_obj_set_style_text_opa(s_tool[0], LV_OPA_COVER, 0);
    set_text_if_changed(s_tool[0], more);
    set_shown(s_tool[0], more[0] != '\0');
}

/* Back to the face: the eyes return over 200 ms (ma_face_anim), the name line fades with them; the hint
 * and the borrowed row go at once and the caption layout is re-placed. */
static void ring_leave(void)
{
    set_shown(s_tool[0], false);
    lv_label_set_text(s_tool[0], "");
    set_shown(s_hint, false);
    s_layout_key = UINT32_MAX;
    if (!lv_obj_has_flag(s_line, LV_OBJ_FLAG_HIDDEN)) {
        line_fade_out(200);
    }
}

static void enter_state(ma_face_state_t st, const apply_t *a, uint32_t now)
{
    const ma_face_state_t prev = s_state;
    const bool had_prev = s_state_valid;

    ma_face_anim_enter(st, now);

    if (st == MA_FACE_MUTED) {
        icon_fade(255, 160);
    } else if (had_prev && prev == MA_FACE_MUTED) {
        icon_fade(0, 160);
    }

    /* captions: none while muted, disconnected or ringing; the error keeps the request line and shows the
     * response line only when the reply audio failed (the caption still shows). */
    s_cap_allowed = (st != MA_FACE_MUTED && st != MA_FACE_DISCONNECTED && st != MA_FACE_RINGING);
    if (!s_cap_allowed) {
        s_hold_armed = false;
        cap_fade(160);
    }
    /* the rows themselves are placed by decor_update (ma_face_layout): P for an error, H or A else */
    if (st == MA_FACE_ERROR) {
        set_shown(s_resp, a->error_id == MA_FACE_ERR_REPLY_AUDIO_FAILED);
        s_hold_armed = false;
    } else {
        set_shown(s_resp, true);
    }

    if (turn_running(st)) {
        s_hold_armed = false; /* the caption stays while a turn runs */
    }
    if (had_prev && st == MA_FACE_IDLE && !s_cap_cancelled) {
        if (turn_running(prev)) {
            s_hold_armed = true; /* hold 4,000 ms (6,000 ms with a tool line) after the turn ends, then fade 400 ms */
            s_hold_deadline_ms = now + (s_tool_n > 0 ? CAPTION_HOLD_TOOLS_MS : CAPTION_HOLD_MS);
        } else if (prev == MA_FACE_ERROR) {
            s_hold_armed = true; /* the 5,000 ms error hold is the hold: fade now */
            s_hold_deadline_ms = now;
            if (!lv_obj_has_flag(s_line, LV_OBJ_FLAG_HIDDEN)) {
                line_fade_out(400);
            }
        }
    }

    if (st == MA_FACE_RINGING) {
        ring_enter(now);
    } else if (had_prev && prev == MA_FACE_RINGING) {
        ring_leave();
    }

    s_state = st;
    s_state_valid = true;
}

/* A view arrived: arm the error hold, then keep the caption in step with the turn. */
static void note_error(const apply_t *a, uint32_t now)
{
    if (a->error_id == MA_FACE_ERR_NONE) {
        s_err_id = 0;
        return;
    }
    if (a->error_id != s_err_id || a->turn_id != s_err_turn) {
        s_err_id = a->error_id;
        s_err_turn = a->turn_id;
        s_error_until_ms = now + ERROR_HOLD_MS;
    }
}

static void note_caption(const apply_t *a)
{
    const bool new_turn = (a->turn_id != s_cap_turn_id);
    if (new_turn) {
        s_cap_turn_id = a->turn_id;
        s_cap_cancelled = false;
        s_hold_armed = false;
        s_decor_ok = true;
        if (!s_cap_visible) {
            decor_reset();
        }
        if (s_cap_allowed) {
            cap_replace(a->request, a->response);
        }
        return;
    }
    if (a->clear_caption) {
        /* cancel: the caption clears over 200 ms and the eyes blink once on their way to idle */
        s_cap_cancelled = true;
        s_hold_armed = false;
        cap_fade(200);
        s_blink_after = true;
        return;
    }
    if (!s_cap_cancelled && s_cap_allowed) {
        cap_update(a->request, a->response);
    }
}

/* The badge, the tool rows and the layout for the current view and state. Layout P for an error or
 * a disconnected face (no badge, no rows: they are removed at once); otherwise H, or A for the
 * on-device agent. The badge shows the router's answerer, the rows the device-composed tool lines;
 * neither is ever read from the reply text. */
static void decor_update(const apply_t *a, ma_face_state_t st)
{
    s_decor_dirty = false;
    if (st == MA_FACE_ERROR || st == MA_FACE_DISCONNECTED) {
        decor_reset();
        s_decor_ok = false;
        layout_apply(MA_FACE_LAYOUT_P, 0);
        return;
    }
    if (!s_decor_ok || s_cap_cancelled || !s_cap_allowed || s_pend) {
        return;
    }
    if (a->prompt_n) {
        /* an announcement or question is not an answer: no badge, no tool rows (UI-SPEC Layout N) */
        if (decor_shown()) {
            decor_reset();
        }
        layout_apply(MA_FACE_LAYOUT_N, 0);
        return;
    }
    const bool agent = (a->answerer == MA_FACE_ANSWER_AGENT);

    if (agent && !s_tools_frozen) {
        for (unsigned i = 0; i < 2 && i < a->tool_slots; i++) {
            const bool fresh = (i >= s_tool_n);
            if (fresh || strcmp(lv_label_get_text(s_tool[i]), a->tool_txt[i]) != 0) {
                lv_label_set_text(s_tool[i], a->tool_txt[i]);
                const bool bad = (a->tool_kind[i] == MA_FACE_TOOL_BLOCKED || a->tool_kind[i] == MA_FACE_TOOL_FAILED);
                lv_obj_set_style_text_color(s_tool[i], lv_color_hex(bad ? COLOR_BAD : COLOR_MUTED_TEXT), 0);
                set_shown(s_tool[i], true);
                decor_fade_in(s_tool[i], tool_opa_exec, TOOL_FADE_MS);
            }
        }
        if (a->tool_slots > s_tool_n) {
            s_tool_n = a->tool_slots;
        }
    }
    if (agent && a->response[0] != '\0') {
        s_tools_frozen = true;
    }
    layout_apply(agent ? MA_FACE_LAYOUT_A : MA_FACE_LAYOUT_H, agent ? s_tool_n : 0);

    const char *text = ma_face_badge_text(a->answerer);
    const bool want = (text != NULL) && (a->answerer != MA_FACE_ANSWER_HA || a->response[0] != '\0');
    if (want && (!s_badge_on || s_badge_ans != a->answerer)) {
        const bool agent_style = (a->answerer == MA_FACE_ANSWER_AGENT);
        lv_label_set_text(s_badge, text);
        lv_obj_set_style_bg_color(s_badge, lv_color_hex(agent_style ? COLOR_AGENT : 0x2A323A), 0);
        lv_obj_set_style_text_color(s_badge, lv_color_hex(agent_style ? 0x000000 : 0xF2F6F8), 0);
        set_shown(s_badge, true);
        s_badge_on = true;
        s_badge_ans = a->answerer;
        decor_fade_in(s_badge, badge_opa_exec, a->answerer == MA_FACE_ANSWER_HA ? BADGE_FADE_HA_MS : BADGE_FADE_MS);
    }
    if (decor_shown()) {
        s_cap_visible = true; /* the badge and rows fade out with the caption */
    }
}

/* ---- Homie: the on-device agent's face replaces the eyes (D-09) ---- */

static uint32_t count_objects(lv_obj_t *o);

static void eyes_shown(bool shown)
{
    set_shown(s_eye[0], shown);
    set_shown(s_eye[1], shown);
}

/* Show or hide Homie for the resolved state. Homie shows when the on-device agent answers in thinking,
 * speaking or idle-hold (idle only while the caption of the turn is still held); an error, a cancel or
 * the end of the hold hides it and the eyes open to the state. Every tick, cheap. */
void ma_face_homie_restore(void)
{
    if (s_homie_on) {
        (void)ma_face_homie_show(s_screen, HOMIE_X, HOMIE_Y, s_homie_mode);
    }
}

static void homie_sync(const apply_t *a, ma_face_state_t st, uint32_t now)
{
    if (ma_face_screen_homie_active()) {
        return; /* the agent screen's homie widget owns the six parts until it closes (plan 04-18) */
    }
    if (st == MA_FACE_ERROR) {
        s_homie_off_turn = a->turn_id;
        s_homie_off_valid = true;
    }
    bool want = ma_face_homie_wanted_for(a->answerer, st);
    if (want && s_homie_off_valid && a->turn_id == s_homie_off_turn) {
        want = false;
    }
    if (want && st == MA_FACE_IDLE) {
        want = s_cap_visible && !s_cap_cancelled;
    }
    if (s_face_paused) {
        want = false; /* Off and Dot-only: nothing of the face draws or moves */
    }
    ma_face_homie_mode_t mode = MA_FACE_HOMIE_IDLE_HOLD;
    if (st == MA_FACE_THINKING || st == MA_FACE_THINKING_AGENT) {
        mode = MA_FACE_HOMIE_THINKING;
    } else if (st == MA_FACE_SPEAKING) {
        mode = MA_FACE_HOMIE_SPEAKING;
    }
    if (want) {
        if (!s_homie_on) {
            ma_face_anim_hold(true, st, now);
            if (!ma_face_homie_show(s_screen, HOMIE_X, HOMIE_Y, mode)) {
                ma_face_anim_hold(false, st, now); /* could not build it: keep the eyes */
                return;
            }
            eyes_shown(false);
            s_homie_on = true;
            s_homie_mode = mode;
            static bool logged;
            if (!logged) {
                logged = true; /* the six parts exist from here on: the count the 40 object budget is read from */
                ESP_LOGI(TAG, "MAFACE objects=%u (homie built)", (unsigned)count_objects(s_screen));
            }
        } else if (mode != s_homie_mode) {
            (void)ma_face_homie_show(s_screen, HOMIE_X, HOMIE_Y, mode);
            s_homie_mode = mode;
        }
    } else if (s_homie_on) {
        ma_face_homie_hide();
        eyes_shown(true);
        s_homie_on = false;
        ma_face_anim_hold(false, st, now);
    }
}

/* ---- touch: the face's own recogniser fed from the display_service observer ---- */

/* Runs inside the LVGL touch read. The face session registers no exit-request callback, so the bottom-edge
 * gesture cannot close it; a swipe is recognised here from the snapshots instead. */
static void touch_observer_cb(const display_service_touch_snapshot_t *snap, void *ctx)
{
    (void)ctx;
    const bool pressed = (snap != NULL && snap->count > 0);
    if (pressed && !s_rec.down) {
        TCH(s_tch_downs++);
    }
    const int16_t x = pressed ? (int16_t)snap->points[0].x : 0;
    const int16_t y = pressed ? (int16_t)snap->points[0].y : 0;
    ma_touch_evt_t e =
        ma_touch_rec_feed_face(&s_rec, pressed, x, y, lv_tick_get(), ma_face_strip_wanted());
    if (e != MA_TOUCH_NONE && (uint8_t)(s_evq_w - s_evq_r) >= 8) {
        TCH(s_tch_evq_full++);
    }
    if (e != MA_TOUCH_NONE && (uint8_t)(s_evq_w - s_evq_r) < 8) {
        TCH(s_tch_events++);
        s_evx[s_evq_w & 7] = s_rec.start_x;
        s_evy[s_evq_w & 7] = s_rec.start_y;
        s_evq[s_evq_w & 7] = (uint8_t)e;
        s_evq_w++;
    }
}

static void process_touch(uint32_t now)
{
    while (s_evq_r != s_evq_w) {
        const uint8_t slot = s_evq_r & 7;
        ma_touch_evt_t e = (ma_touch_evt_t)s_evq[slot];
        const int32_t tx = s_evx[slot];
        const int32_t ty = s_evy[slot];
        s_evq_r++;
        if (ma_face_overlay_consent_is_open()) {
            /* D-13: while the prompt is open only a tap on one of its two buttons answers. Everything else
             * (any other tap, a swipe, a strip gesture) is consumed here, before the card, chip and cancel paths. */
            const ma_face_consent_hit_t hit = (e == MA_TOUCH_TAP) ? ma_face_consent_hit(tx, ty) : MA_FACE_CONSENT_HIT_NONE;
            if (hit != MA_FACE_CONSENT_HIT_NONE) {
                ma_face_overlay_consent_set(false, now); /* closed before the callback: a second tap cannot answer twice */
                ma_face_cbs_t c = get_cbs();
                if (c.on_consent != NULL) {
                    c.on_consent(hit == MA_FACE_CONSENT_HIT_ALLOW, c.ctx);
                }
            }
            continue;
        }
        if (ma_face_screen_shown() && e != MA_TOUCH_TAP) {
            continue; /* an agent screen answers to a tap only: no strip, no card, no swipe */
        }
        switch (e) {
        case MA_TOUCH_SWIPE_UP:
            if (s_state != MA_FACE_RINGING && !ma_face_overlay_card_is_open()) { /* ignored in the ring view and with the card up */
                ma_face_strip_show(true, now);
            }
            break;
        case MA_TOUCH_STRIP_TOUCH:
            ma_face_strip_touched(now);
            break;
        case MA_TOUCH_STRIP_SWIPE_DOWN:
        case MA_TOUCH_HIDE_STRIP: /* a tap outside the strip hides it and is consumed */
            ma_face_strip_show(false, now);
            break;
        case MA_TOUCH_TAP:
            TCH(s_tch_taps++);
            TCH(s_tch_last_state = (uint8_t)s_state);
            TCH(s_tch_last_stage = (uint8_t)s_stage);
            if (ma_face_overlay_card_is_open()) {
                TCH(s_tch_card++);
                ma_face_overlay_card_set(false, now); /* any tap closes the card and is consumed */
                break;
            }
            if (s_state != MA_FACE_RINGING && s_stage == MA_FACE_STAGE_ACTIVE &&
                (!turn_running(s_state) || s_cur.prompt_n) && ma_face_overlay_chip_hit(tx, ty)) {
                TCH(s_tch_chip++);
                ma_face_strip_show(false, now);
                ma_face_overlay_card_set(true, now);
                break;
            }
            /* a turn to cancel, a ring to stop (D-08: the hub does it), or a dark screen to wake */
            /* UI-05: a tap on an agent screen goes to the hub, which returns to the face */
            if (turn_running(s_state) || s_state == MA_FACE_RINGING || s_stage != MA_FACE_STAGE_ACTIVE ||
                ma_face_screen_shown()) {
                ma_face_cbs_t c = get_cbs();
                if (c.on_cancel_tap != NULL) {
                    TCH(s_tch_fwd++);
                    c.on_cancel_tap(c.ctx);
                }
            } else {
                TCH(s_tch_ignored++);
            }
            break;
        case MA_TOUCH_NONE:
        default:
            break;
        }
    }
}

/* ---- frame counter and object count ---- */

static void render_ready_cb(lv_event_t *e)
{
    (void)e;
    if (lv_anim_count_running() > 0) {
        s_frames++;
    }
}

static uint32_t count_objects(lv_obj_t *o)
{
    uint32_t n = 1;
    uint32_t kids = lv_obj_get_child_count(o);
    for (uint32_t i = 0; i < kids; i++) {
        n += count_objects(lv_obj_get_child(o, (int32_t)i));
    }
    return n;
}

static void fps_tick(uint32_t now)
{
    uint32_t running = lv_anim_count_running();
    if (running > 0) {
        s_win_anim_ms += TICK_MS;
    }
    if (running > s_win_peak_anims) {
        s_win_peak_anims = running;
    }
    if (s_win_start_ms == 0) {
        s_win_start_ms = now;
        return;
    }
    if (now - s_win_start_ms >= FPS_WINDOW_MS) {
        if (s_win_anim_ms > 0) {
            /* frames drawn while an animation ran, over the time one ran in this window */
            ESP_LOGI(TAG, "MAFPS frames=%u window_ms=%u anim_ms=%u peak_anims=%u",
                     (unsigned)(s_frames - s_win_frames), (unsigned)FPS_WINDOW_MS,
                     (unsigned)s_win_anim_ms, (unsigned)s_win_peak_anims);
        }
#if CONFIG_MA_TOUCH_TRACE
        const uint32_t sum = s_tch_downs + s_tch_events + s_tch_evq_full + s_tch_taps;
        if (sum != s_tch_log_sum) { /* only when a touch happened in this window */
            s_tch_log_sum = sum;
            ESP_LOGI(TAG, "MATOUCH downs=%u events=%u evq_full=%u taps=%u fwd=%u card=%u chip=%u ignored=%u last_state=%u last_stage=%u",
                     (unsigned)s_tch_downs, (unsigned)s_tch_events, (unsigned)s_tch_evq_full, (unsigned)s_tch_taps,
                     (unsigned)s_tch_fwd, (unsigned)s_tch_card, (unsigned)s_tch_chip, (unsigned)s_tch_ignored,
                     (unsigned)s_tch_last_state, (unsigned)s_tch_last_stage);
        }
#endif
        s_win_frames = s_frames;
        s_win_anim_ms = 0;
        s_win_peak_anims = 0;
        s_win_start_ms = now;
    }
}

/* ---- the 16 ms tick (LVGL task) ---- */

static void tick_cb(lv_timer_t *t)
{
    (void)t;
    const uint32_t now = lv_tick_get();
    static apply_t in_view;
    bool timers_changed = false;
    int pend_volume;
    int pend_muted;
    const bool changed = take_dirty(&in_view, &pend_volume, &pend_muted);
    if (pend_volume >= 0) {
        ma_face_strip_set_volume(pend_volume);
    }
    if (pend_muted >= 0) {
        ma_face_strip_set_muted(pend_muted != 0);
    }
    pend_t pend;
    if (take_timers(&s_timers_cur, &pend)) {
        ma_face_overlay_set_timers(&s_timers_cur, now);
        timers_changed = true;
    }
    if (pend.close_card) {
        ma_face_overlay_card_set(false, now);
    }
    if (pend.consent >= 0) {
        if (pend.consent > 0) {
            ma_face_strip_show(false, now); /* the strip would sit over the buttons */
        }
        ma_face_overlay_consent_set(pend.consent > 0, now);
    }
    if (pend.dot >= 0) {
        ma_face_overlay_set_dot(pend.dot != 0);
    }
    if (pend.stage >= 0) {
        ma_face_overlay_set_stage((ma_face_stage_t)pend.stage);
        s_stage = ma_face_overlay_stage();
        s_stage_pub = s_stage;
    }
    /* Off (once its fade is done) and Dot-only pause the eyes; Homie is sent away by homie_sync below */
    const bool dark = ma_face_overlay_stage_pauses_face();
    if (dark != s_face_paused) {
        s_face_paused = dark;
        ma_face_anim_pause(dark, now);
    }
    process_touch(now);
    if (changed) {
        s_cur = in_view;
        note_error(&s_cur, now);
    }

    ma_face_inputs_t in = {
        .link = effective_link(&s_cur),
        .turn = s_cur.turn,
        .muted = s_cur.muted,
        .error_id = s_cur.error_id,
        .error_until_ms = s_error_until_ms,
        .now_ms = now,
        .handoff = s_cur.handoff,
        .ringing = s_timers_cur.ringing > 0,
    };
    const ma_face_state_t st = ma_face_resolve(&in);
    const bool state_changed = !s_state_valid || st != s_state;
    if (state_changed) {
        const bool was_turn = s_state_valid && turn_running(s_state);
        enter_state(st, &s_cur, now);
        if (turn_running(st) && !was_turn) {
            ma_face_strip_show(false, now); /* a turn start hides the strip and clears the card */
            ma_face_overlay_card_set(false, now);
        }
    }
    if (changed) {
        note_caption(&s_cur);
        if (s_cur.blink_icon) {
            icon_blink();
        }
    }
    if (state_changed || changed) {
        update_lines(st, &s_cur);
    }
    if (st == MA_FACE_RINGING && (state_changed || changed || timers_changed)) {
        ring_apply();
    }
    if (state_changed || changed || s_decor_dirty) {
        decor_update(&s_cur, st);
    }
    homie_sync(&s_cur, st, now);
    if (pend.look && !s_homie_on && !s_face_paused && st == MA_FACE_IDLE) {
        (void)ma_face_anim_look_up(); /* never with Homie, a turn, a ring or a dark screen; no sound, no caption */
    }
    ma_face_homie_tick(now);
    if (s_blink_after && s_state == MA_FACE_IDLE) {
        s_blink_after = false;
        ma_face_anim_blink_now();
    }
    if (s_hold_armed && (int32_t)(now - s_hold_deadline_ms) >= 0) {
        s_hold_armed = false;
        cap_fade(400);
    }
    ma_face_anim_tick(now);
    ma_face_strip_tick(now);
    ma_face_overlay_tick(now);
    ma_face_screen_tick(now); /* plan 04-17: build, time-box and delete the agent screen */
    fps_tick(now);
}

/* ---- screen ---- */

static esp_err_t build_screen_locked(void)
{
    lv_obj_t *screen = lv_obj_create(NULL);
    if (screen == NULL) {
        return ESP_ERR_NO_MEM;
    }
    lv_obj_remove_flag(screen, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_set_style_bg_color(screen, lv_color_hex(0x000000), 0);
    lv_obj_set_style_bg_opa(screen, LV_OPA_COVER, 0);

    lv_obj_t *left = make_eye(screen, EYE_LEFT_X);
    lv_obj_t *right = make_eye(screen, EYE_RIGHT_X);
    ma_face_layout_t l0;
    ma_face_layout(MA_FACE_LAYOUT_H, 0, &l0);
    lv_obj_t *req = make_label(screen, &lv_font_montserrat_20, 0x8A97A0, l0.req_y, l0.req_h);
    lv_obj_t *resp = make_label(screen, &lv_font_montserrat_24, 0xF2F6F8, l0.resp_y, l0.resp_h);
    lv_obj_t *line = make_label(screen, &lv_font_montserrat_24, 0xF2F6F8, LINE_Y_DISCONNECTED, LINE_H);
    lv_obj_t *hint = make_label(screen, &lv_font_montserrat_20, 0x8A97A0, HINT_Y, HINT_H);
    lv_obj_t *tool_a = make_label(screen, &lv_font_montserrat_20, COLOR_MUTED_TEXT, 352, MA_FACE_TOOL_H);
    lv_obj_t *tool_b = make_label(screen, &lv_font_montserrat_20, COLOR_MUTED_TEXT, 374, MA_FACE_TOOL_H);
    lv_obj_t *badge = lv_label_create(screen);
    if (badge != NULL) {
        /* a pill: background on the label itself (one object), width follows the text, never wraps */
        lv_obj_remove_flag(badge, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
        lv_label_set_long_mode(badge, LV_LABEL_LONG_CLIP);
        lv_obj_set_size(badge, LV_SIZE_CONTENT, LV_SIZE_CONTENT);
        lv_obj_set_style_text_font(badge, &lv_font_montserrat_20, 0);
        lv_obj_set_style_bg_color(badge, lv_color_hex(0x2A323A), 0);
        lv_obj_set_style_bg_opa(badge, LV_OPA_COVER, 0);
        lv_obj_set_style_radius(badge, 12, 0);
        lv_obj_set_style_pad_hor(badge, 12, 0);
        lv_obj_set_style_pad_ver(badge, 1, 0);
        lv_label_set_text(badge, "");
    }
    if (left == NULL || right == NULL || req == NULL || resp == NULL || line == NULL ||
        hint == NULL || tool_a == NULL || tool_b == NULL || badge == NULL || !ma_face_anim_build(screen, left, right) || !ma_face_strip_build(screen) ||
        !ma_face_icon_create(&s_icon, screen, MIC_X, MIC_Y, MIC_SIZE, 0xFF6B6B, 0xFF6B6B,
                             0x000000)) {
        lv_obj_delete(screen);
        return ESP_ERR_NO_MEM;
    }
    ma_face_icon_show_slash(&s_icon, true);
    set_shown(s_icon.box, false);
    ma_face_icon_set_level(&s_icon, 0);
    s_eye[0] = left;
    s_eye[1] = right;
    s_screen = screen;
    s_homie_on = false;
    s_homie_off_valid = false;
    ma_face_homie_set_home(screen);
    s_req = req;
    s_resp = resp;
    s_line = line;
    s_hint = hint;
    s_badge = badge;
    s_tool[0] = tool_a;
    s_tool[1] = tool_b;
    set_shown(s_line, false);
    set_shown(s_hint, false);
    decor_reset();
    s_decor_ok = false;
    s_decor_dirty = false;
    s_layout_key = UINT32_MAX;
    layout_apply(MA_FACE_LAYOUT_H, 0);

    ma_face_strip_set_cbs(&(ma_face_strip_cbs_t){.on_mute = fwd_mute, .on_volume = fwd_volume});
    ma_touch_rec_init(&s_rec);
    s_cur.link = MA_LINK_HA_DOWN;
    s_cap_allowed = false;
    s_state_valid = false;
    s_tick = lv_timer_create(tick_cb, TICK_MS, NULL);
    lv_display_t *disp = display_service_session_display(s_session);
    if (disp != NULL) {
        lv_display_add_event_cb(disp, render_ready_cb, LV_EVENT_RENDER_READY, NULL);
    }
    if (!ma_face_overlay_build(disp)) {
        ESP_LOGW(TAG, "no overlay: the timer chip is unavailable");
    }
    esp_err_t err = display_service_session_load_screen_locked(s_session, screen);
    ma_face_screen_attach(s_session, screen); /* plan 04-17: where an agent screen returns to */
    if (err == ESP_OK) {
        ESP_LOGI(TAG, "MAFACE objects=%u", (unsigned)count_objects(screen));
    }
    return err;
}

esp_err_t ma_face_start(void)
{
    ma_mem_mark("face.pre");
    esp_err_t first_err = ESP_OK;

    if (s_ready) {
        ma_mem_mark("face.post");
        return ESP_OK;
    }
    if (s_mutex == NULL) {
        s_mutex = xSemaphoreCreateMutex();
        if (s_mutex == NULL) {
            ESP_LOGE(TAG, "mutex: no memory");
            ma_mem_mark("face.post");
            return ESP_ERR_NO_MEM;
        }
        ma_face_view_init(&s_latest);
    }

    esp_err_t err = ma_face_baseline_start();
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "baseline: %s", esp_err_to_name(err));
        ma_mem_mark("face.post");
        return err;
    }

    /* No exit-request callback is set: the bottom-edge exit gesture cannot close the face. */
    const display_service_session_config_t cfg = {
        .owner_name = "ma_face",
        .mode = DISPLAY_SERVICE_MODE_EXCLUSIVE_LVGL,
    };
    err = display_service_open(&cfg, &s_session);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "open session: %s", esp_err_to_name(err));
        s_session = NULL;
        ma_mem_mark("face.post");
        return err;
    }

    err = display_service_session_lock(s_session);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "session lock: %s", esp_err_to_name(err));
        first_err = err;
    } else {
        err = build_screen_locked();
        display_service_session_unlock(s_session);
        if (err != ESP_OK) {
            ESP_LOGE(TAG, "face screen: %s", esp_err_to_name(err));
            first_err = err;
        }
    }

    s_ready = (first_err == ESP_OK);
    if (s_ready) {
        err = display_service_set_touch_observer(touch_observer_cb, NULL);
        if (err != ESP_OK) {
            ESP_LOGW(TAG, "touch observer: %s", esp_err_to_name(err));
        }
        /* The listener publishes the current Wi-Fi state on registration. */
        err = wifi_manager_register_event_callback(wifi_event_cb, NULL);
        if (err != ESP_OK) {
            ESP_LOGW(TAG, "wifi listener: %s", esp_err_to_name(err));
        }
        ESP_LOGI(TAG, "face shown");
    }
    ma_mem_mark("face.post");
    return first_err;
}

bool ma_face_is_ready(void)
{
    return s_ready;
}
