/*
 * ma_face: exclusive LVGL session with the idle eyes (UI-SPEC "Face States": idle,
 * two 96 x 120 capsules, fill #9DB4C0, centre y 176, on #000000).
 *
 * Every LVGL call is made under display_service_session_lock(). Nothing here aborts the
 * boot: failures are logged with esp_err_to_name and returned (T-02-09).
 */
#include <stdbool.h>

#include "esp_err.h"
#include "esp_log.h"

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

static display_service_session_handle_t s_session;
static bool s_ready;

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
    if (left == NULL || right == NULL) {
        lv_obj_delete(screen);
        return ESP_ERR_NO_MEM;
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
