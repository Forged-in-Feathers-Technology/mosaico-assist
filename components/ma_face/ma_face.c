/*
 * ma_face: exclusive LVGL session with the eyes and the caption (UI-SPEC "Face States").
 *
 * Every LVGL call is made on the LVGL task or under display_service_session_lock(). Other tasks
 * only call ma_face_set_view(), which merges into a mutex-protected latest view; a 16 ms lv_timer
 * on the LVGL task applies it. Nothing here aborts the boot: failures are logged with
 * esp_err_to_name and returned (T-02-09).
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

static const char *TAG = "ma_face";

#define EYE_W 96
#define EYE_H 120
#define EYE_RADIUS 48
#define EYE_LEFT_X 96
#define EYE_RIGHT_X 288
#define EYE_CENTRE_Y 176

#define EYE_IDLE_COLOR 0x9DB4C0
#define EYE_LISTEN_COLOR 0x4FC3F7
#define CAP_X 48
#define CAP_W 384
#define REQ_Y 296
#define REQ_H 44
#define RESP_Y 348
#define RESP_H 84
/* Only this much of a caption can be seen in its box, so only this much goes into the label. */
#define REQ_SHOWN_MAX 160
#define RESP_SHOWN_MAX 256
#define TICK_MS 16

typedef struct {
    ma_link_t link;
    ma_face_turn_t turn;
    bool muted;
    int error_id;
    uint32_t turn_id;
    char request[REQ_SHOWN_MAX];
    char response[RESP_SHOWN_MAX];
} apply_t;

static display_service_session_handle_t s_session;
static bool s_ready;
static SemaphoreHandle_t s_mutex;
static ma_face_view_t s_latest; /* newest accepted view, guarded by s_mutex */
static bool s_dirty;
static lv_obj_t *s_eye[2];
static lv_obj_t *s_req;
static lv_obj_t *s_resp;
static lv_timer_t *s_tick;
static ma_face_state_t s_state = MA_FACE_IDLE;
static bool s_state_valid;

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

/* Copy the newest view out when it changed. The one-shot flags are consumed here. */
static bool take_dirty_view(apply_t *out)
{
    bool had = false;
    if (xSemaphoreTake(s_mutex, pdMS_TO_TICKS(5)) != pdTRUE) {
        return false;
    }
    if (s_dirty) {
        out->link = s_latest.link;
        out->turn = s_latest.turn;
        out->muted = s_latest.muted;
        out->error_id = s_latest.error_id;
        out->turn_id = s_latest.turn_id;
        strlcpy(out->request, s_latest.request_text, sizeof(out->request));
        strlcpy(out->response, s_latest.response_text, sizeof(out->response));
        s_latest.clear_caption = false;
        s_latest.blink_mic_icon = false;
        s_dirty = false;
        had = true;
    }
    xSemaphoreGive(s_mutex);
    return had;
}

static lv_obj_t *make_eye(lv_obj_t *screen, int32_t x)
{
    lv_obj_t *eye = lv_obj_create(screen);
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

static void eyes_set_height(int32_t h)
{
    for (int i = 0; i < 2; i++) {
        lv_obj_set_height(s_eye[i], h);
        lv_obj_set_y(s_eye[i], EYE_CENTRE_Y - h / 2);
        lv_obj_set_style_radius(s_eye[i], h / 2 < EYE_RADIUS ? h / 2 : EYE_RADIUS, 0);
    }
}

static void eyes_set_color(uint32_t rgb)
{
    for (int i = 0; i < 2; i++) {
        lv_obj_set_style_bg_color(s_eye[i], lv_color_hex(rgb), 0);
    }
}

static void pulse_exec(void *var, int32_t v)
{
    (void)var;
    eyes_set_height(v);
}

static void pulse_stop(void)
{
    lv_anim_delete(NULL, pulse_exec);
    eyes_set_height(EYE_H);
}

static void pulse_start(void)
{
    lv_anim_delete(NULL, pulse_exec);
    lv_anim_t a;
    lv_anim_init(&a);
    lv_anim_set_var(&a, s_eye[0]);
    lv_anim_set_exec_cb(&a, pulse_exec);
    lv_anim_set_values(&a, EYE_H, 136);
    lv_anim_set_duration(&a, 500);
    lv_anim_set_reverse_duration(&a, 500);
    lv_anim_set_path_cb(&a, lv_anim_path_ease_in_out);
    lv_anim_set_repeat_count(&a, LV_ANIM_REPEAT_INFINITE);
    lv_anim_start(&a);
}

/* LV_LABEL_LONG_DOT: fixed-size box, dot-truncated, never scrolls (T-02-23). */
static lv_obj_t *make_caption(lv_obj_t *screen, const lv_font_t *font, uint32_t rgb, int32_t y,
                              int32_t h)
{
    lv_obj_t *l = lv_label_create(screen);
    lv_obj_remove_flag(l, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_label_set_long_mode(l, LV_LABEL_LONG_DOT);
    lv_obj_set_pos(l, CAP_X, y);
    lv_obj_set_size(l, CAP_W, h);
    lv_obj_set_style_text_font(l, font, 0);
    lv_obj_set_style_text_color(l, lv_color_hex(rgb), 0);
    lv_obj_set_style_text_align(l, LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_text_static(l, "");
    return l;
}

static void apply_view(const apply_t *a)
{
    ma_face_inputs_t in = {
        .link = a->link,
        .turn = a->turn,
        .muted = a->muted,
        .error_id = a->error_id,
        .now_ms = lv_tick_get(),
    };
    ma_face_state_t st = ma_face_resolve(&in);
    if (!s_state_valid || st != s_state) {
        if (st == MA_FACE_LISTENING) {
            eyes_set_color(EYE_LISTEN_COLOR);
            pulse_start();
        } else {
            pulse_stop();
            eyes_set_color(EYE_IDLE_COLOR);
        }
        s_state = st;
        s_state_valid = true;
    }
    lv_label_set_text(s_req, a->request);
    lv_label_set_text(s_resp, a->response);
}

static void tick_cb(lv_timer_t *t)
{
    (void)t;
    apply_t a;
    if (take_dirty_view(&a)) {
        apply_view(&a);
    }
}

static esp_err_t build_idle_screen_locked(void)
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
    lv_obj_t *req = make_caption(screen, &lv_font_montserrat_20, 0x8A97A0, REQ_Y, REQ_H);
    lv_obj_t *resp = make_caption(screen, &lv_font_montserrat_24, 0xF2F6F8, RESP_Y, RESP_H);
    if (left == NULL || right == NULL || req == NULL || resp == NULL) {
        lv_obj_delete(screen);
        return ESP_ERR_NO_MEM;
    }
    s_eye[0] = left;
    s_eye[1] = right;
    s_req = req;
    s_resp = resp;
    if (s_tick == NULL) {
        s_tick = lv_timer_create(tick_cb, TICK_MS, NULL);
    }
    return display_service_session_load_screen_locked(s_session, screen);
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

    /* No exit_request_cb: the bottom-edge exit gesture cannot close the face. */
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
        err = build_idle_screen_locked();
        display_service_session_unlock(s_session);
        if (err != ESP_OK) {
            ESP_LOGE(TAG, "idle screen: %s", esp_err_to_name(err));
            first_err = err;
        }
    }

    s_ready = (first_err == ESP_OK);
    if (s_ready) {
        ESP_LOGI(TAG, "idle face shown");
    }
    ma_mem_mark("face.post");
    return first_err;
}

bool ma_face_is_ready(void)
{
    return s_ready;
}
