/*
 * ma_voice face glue: turns the core's views and the link status into ma_face views, and forwards
 * the face's gestures to the service queue. Callbacks from the face run on the LVGL task: they
 * only post and return. This file includes the face headers, so it never includes the link headers
 * (both define MA_LINK_* enumerators); the service passes the link as ma_voice_glue_link_t.
 */
#include <stdlib.h>
#include <string.h>

#include "esp_heap_caps.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "ma_face.h"
#include "ma_voice_map.h"
#include "ma_voice_priv.h"

static const char *TAG = "ma_voice_glue";

static ma_face_view_t *s_view;       /* the newest view pushed, kept for link-only updates */
static SemaphoreHandle_t s_lock;
static ma_voice_glue_link_t s_link = MA_GLUE_LINK_HA_DOWN;

static ma_link_t map_link(ma_voice_glue_link_t l)
{
    switch (l) {
    case MA_GLUE_LINK_UNCONFIGURED: return MA_LINK_UNCONFIGURED;
    case MA_GLUE_LINK_WIFI_DOWN:    return MA_LINK_WIFI_DOWN;
    case MA_GLUE_LINK_AUTH_FAILED:  return MA_LINK_AUTH_FAILED;
    case MA_GLUE_LINK_UP:           return MA_LINK_UP;
    case MA_GLUE_LINK_HA_DOWN:
    default:                        return MA_LINK_HA_DOWN;
    }
}

static ma_face_turn_t map_turn(ma_voice_turn_state_t s)
{
    switch (s) {
    case MA_VOICE_LISTENING: case MA_VOICE_TONE_IN: return MA_FACE_TURN_LISTENING;
    case MA_VOICE_ENDING: case MA_VOICE_THINKING:   return MA_FACE_TURN_THINKING;
    case MA_VOICE_SPEAKING:                         return MA_FACE_TURN_SPEAKING;
    case MA_VOICE_IDLE:
    default:                                        return MA_FACE_TURN_IDLE;
    }
}

static void push_locked(uint32_t turn_id)
{
    s_view->turn_id = turn_id;
    s_view->link = map_link(s_link);
    if (s_link == MA_GLUE_LINK_AUTH_FAILED && s_view->error_id == MA_FACE_ERR_NONE) {
        s_view->error_id = MA_FACE_ERR_TOKEN_REJECTED;
    } else if (s_link != MA_GLUE_LINK_AUTH_FAILED && s_view->error_id == MA_FACE_ERR_TOKEN_REJECTED) {
        s_view->error_id = MA_FACE_ERR_NONE;
    }
    esp_err_t err = ma_face_set_view(s_view);
    if (err != ESP_OK && err != ESP_ERR_INVALID_VERSION) {
        ESP_LOGD(TAG, "set_view: %s", esp_err_to_name(err));
    }
    if (err == ESP_OK || err == ESP_ERR_INVALID_VERSION) {
        s_view->clear_caption = false;  /* one-shots go out once, but not past a timed-out push (IN-03) */
        s_view->blink_mic_icon = false;
    }
}

void ma_voice_glue_apply_view(const ma_voice_view_t *v, uint32_t turn_id)
{
    if (s_view == NULL || v == NULL) {
        return;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_view->turn = map_turn(v->turn_state);
    s_view->muted = v->muted;
    s_view->error_id = ma_voice_map_error(v->error);  /* explicit: Phase 3 ids are not the voice values */
    s_view->answerer = ma_voice_map_answerer(v->answerer);
    s_view->handoff = v->handoff;
    s_view->tool_count = v->tool_count;
    s_view->tool_a_kind = ma_voice_map_tool_kind(v->tool_first.kind);
    strlcpy(s_view->tool_a_name, v->tool_first.name, sizeof s_view->tool_a_name);
    strlcpy(s_view->tool_a_outcome, v->tool_first.outcome, sizeof s_view->tool_a_outcome);
    s_view->tool_b_kind = ma_voice_map_tool_kind(v->tool_last.kind);
    strlcpy(s_view->tool_b_name, v->tool_last.name, sizeof s_view->tool_b_name);
    strlcpy(s_view->tool_b_outcome, v->tool_last.outcome, sizeof s_view->tool_b_outcome);
    strlcpy(s_view->request_text, v->request_text != NULL ? v->request_text : "", sizeof s_view->request_text);
    strlcpy(s_view->response_text, v->response_text != NULL ? v->response_text : "", sizeof s_view->response_text);
    s_view->clear_caption = v->clear_caption;
    s_view->blink_mic_icon = v->blink_mic_icon;
    /* A voice turn is never an announcement: the prompt an announcement left behind must not ride into
     * the next turn's views. A question's prompt follows the core's view: QUESTION from the ask until the
     * transcript arrives or the turn ends (plan 04-15; the face shows Layout N, then Layout H). */
    if (v->prompt_kind == MA_VOICE_PROMPT_QUESTION) {
        s_view->prompt_kind = MA_FACE_PROMPT_QUESTION;
        strlcpy(s_view->prompt_text, v->prompt_text != NULL ? v->prompt_text : "", sizeof s_view->prompt_text);
    } else {
        s_view->prompt_kind = MA_FACE_PROMPT_NONE;
        s_view->prompt_text[0] = '\0';
    }
    push_locked(turn_id);
    xSemaphoreGive(s_lock);
    if (v->turn_state == MA_VOICE_IDLE) {
        ma_face_set_muted(v->muted);  /* a deferred mute has landed: confirm or correct the strip */
    }
}

/* An HA announcement (HA-05, D-01): the speaking eyes with the "Announcement" label (Layout N, no text
 * row); when it ends the face goes idle and holds the caption 4,000 ms, then fades it over 400 ms.
 * It rides on the id of the last turn so the next turn (a larger id) clears the prompt. */
void ma_voice_glue_announce(bool active, uint32_t turn_id)
{
    if (s_view == NULL) {
        return;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (active) {
        s_view->turn = MA_FACE_TURN_SPEAKING;
        s_view->error_id = MA_FACE_ERR_NONE;
        s_view->answerer = MA_FACE_ANSWER_NONE;
        s_view->handoff = false;
        s_view->tool_count = 0;
        s_view->request_text[0] = '\0';
        s_view->response_text[0] = '\0';
        s_view->prompt_kind = MA_FACE_PROMPT_ANNOUNCE;
        s_view->prompt_text[0] = '\0';
        s_view->clear_caption = true;
    } else {
        s_view->turn = MA_FACE_TURN_IDLE;
    }
    push_locked(turn_id);
    xSemaphoreGive(s_lock);
}

/* The timer core's view to the face (HA-04): sent on every change and once a second while one runs. */
void ma_voice_glue_set_timers(const ma_timer_view_t *v)
{
    ma_face_timers_t t;
    memset(&t, 0, sizeof t);
    if (v != NULL) {
        t.n = v->n > 3 ? 3 : v->n;
        for (uint8_t i = 0; i < t.n; i++) {
            strlcpy(t.e[i].name, v->e[i].name, sizeof t.e[i].name);
            t.e[i].remaining_s = v->e[i].remaining_s;
            t.e[i].due = v->e[i].due;
        }
        t.ringing = v->ringing;
        t.ring_generic = v->ring_generic;
        strlcpy(t.ring_name, v->ring_name, sizeof t.ring_name);
    }
    ma_face_set_timers(&t);
}

void ma_voice_glue_set_link(ma_voice_glue_link_t link, uint32_t turn_id)
{
    if (s_view == NULL) {
        return;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_link = link;
    push_locked(turn_id);
    xSemaphoreGive(s_lock);
}

void ma_voice_glue_set_volume(int pct)
{
    ma_face_set_volume(pct);
}

void ma_voice_glue_set_muted(bool muted)
{
    ma_face_set_muted(muted);
}

static void on_cancel_tap(void *ctx)
{
    (void)ctx;
    ma_voice_post_tap();
}

static void on_consent(bool allow, void *ctx)
{
    (void)ctx;
    ma_voice_post_consent_answer(allow);   /* LVGL task: only post; the hub decides whether it counts */
}

static void on_mute(bool muted, void *ctx)
{
    (void)ctx;
    ma_voice_post_mute(muted);
}

static void on_volume(int pct, bool final, void *ctx)
{
    (void)ctx;
    ma_voice_post_volume(pct, final);
}

esp_err_t ma_voice_glue_init(void)
{
    if (s_view != NULL) {
        return ESP_ERR_INVALID_STATE;
    }
    s_lock = xSemaphoreCreateMutex();
    s_view = heap_caps_calloc(1, sizeof *s_view, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (s_view == NULL) {
        s_view = calloc(1, sizeof *s_view);
    }
    if (s_lock == NULL || s_view == NULL) {
        return ESP_ERR_NO_MEM;
    }
    ma_face_view_init(s_view);
    static const ma_face_cbs_t cbs = {
        .on_cancel_tap = on_cancel_tap,
        .on_mute = on_mute,
        .on_volume = on_volume,
        .on_consent = on_consent,
        .ctx = NULL,
    };
    ma_face_set_callbacks(&cbs);
    return ESP_OK;
}
