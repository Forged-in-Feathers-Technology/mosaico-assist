/*
 * ma_voice service: the one task that owns the pure turn core (ma_voice_core.h). Everything else
 * (button, link, face, player, timers) only posts an input to its queue. After every core call the
 * task drains the core's actions and executes them in order (PLAY_TONE, OPEN_CAPTURE, SEND_*, ...).
 *
 * Capture frames are read by this task as well (non-blocking, 20 ms frames) so the core has a
 * single caller; the sink write of a frame happens before the actions the same frame produced.
 *
 * Privacy (VOX-02, T-02-25, UI-02): the capture subscriber is opened only by the core's
 * OPEN_CAPTURE, which only a press can cause. Log lines carry counts, codes and times, never text,
 * a URL or the token.
 */
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "esp_board_manager_includes.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "ma_agent.h"
#include "ma_ha_cfg.h"
#include "ma_ha_link.h"
#include "ma_ha_proto.h"
#include "ma_memprobe.h"
#include "ma_voice.h"
#include "ma_voice_priv.h"

static const char *TAG = "ma_voice";

#define PRESS_MAX_MS     1500   /* D-01: a release after a shorter press starts a turn, a longer hold does nothing */
#define VOLUME_DEBOUNCE_US 500000
#define PRIVACY_WINDOW_US  (300ll * 1000000ll)
#define QUEUE_LEN        24
#define SLOT_COUNT       4
#define PEND_MAX         8
#define SERVICE_STACK    8192
#define SERVICE_PRIO     5
#define TONE_GRACE_MS    250
#define PLAY_DONE_HOLD_MS 150
#define SINK_FAILS_MAX   3
#define URL_BUF          2560

typedef enum {
    IN_PRESS = 0,
    IN_TAP,
    IN_MUTE,
    IN_VOLUME,
    IN_STATUS,
    IN_MSG,
    IN_PLAY,
    IN_VOL_PERSIST,
    IN_MAPRIV,
    IN_AGENT_REPLY,   /* slot->text is the reply, turn is the turn it was submitted under */
    IN_AGENT_ERROR,   /* val is a ma_voice_error_t */
    IN_AGENT_TOOL,    /* slot->tool is one tool line */
    IN_TIMER,         /* slot->timer is one Wyoming timer event (plan 04-14) */
    IN_ANN_READY,     /* turn = announcement id, val = rate, arg = samples */
    IN_ANN_CANCEL,    /* turn = announcement id */
    IN_ANN_FEED,      /* turn = announcement id, flag = the feed played to the end */
    IN_CFG,           /* the cfg changed: re-read the screen times */
    IN_PRES,          /* val = ma_voice_sat_pres_t, flag = camera stream open */
    IN_QUESTION,      /* slot->text is a prompt from HA's question helper (plan 04-15) */
    IN_SCREEN,        /* the agent's screen request waits in the hub's request slot (plan 04-17) */
    IN_CONSENT_ASK,   /* flag = presence asks (true) or withdraws (false) the camera prompt (plan 05-09) */
    IN_CONSENT_ANSWER,/* flag = a tap on Allow (true) or Deny (false) reached the face (plan 05-09) */
} in_kind_t;

/* What the link told us, copied out of the callback (the link's pointers die with the call). */
typedef struct {
    uint32_t id;
    int kind;   /* ma_ha_msg_kind_t */
    int event;  /* ma_ha_event_kind_t */
    bool success;
    bool has_conv;
    uint8_t handler_id;
    char error_code[MA_HA_ERROR_CODE_MAX];
    char text[MA_HA_TEXT_MAX];
    char url[MA_HA_URL_MAX];
    char mime[MA_HA_MIME_MAX];
    ma_voice_tool_t tool;   /* IN_AGENT_TOOL; inside the range on_message clears */
    ma_conv_result_t conv;
    ma_timer_evt_t timer;   /* IN_TIMER; set whole by the poster, never cleared by the memset above */
} msg_slot_t;

typedef struct {
    uint8_t kind;
    bool flag;
    int val;
    uint32_t turn;
    uint32_t arg;
    msg_slot_t *slot;
} in_t;

typedef struct {
    bool is_tone;
    ma_voice_evt_kind_t kind;
    const char *code;
    ma_tone_id_t tone;
    ma_voice_error_t err;   /* AGENT_ERROR */
} pend_t;

static bool s_started;
static app_settings_service_handle_t s_settings;
static ma_voice_core_t *s_core;
static QueueHandle_t s_q;
static QueueHandle_t s_free;
static msg_slot_t *s_slots;
static esp_timer_handle_t s_vol_timer;
static esp_timer_handle_t s_priv_timer;
static char *s_url;
static ma_voice_action_t s_acts[MA_VOICE_ACTIONS_MAX];
static pend_t s_pend[PEND_MAX];
static size_t s_npend;

static ma_ha_link_status_t s_link_status = MA_LINK_UNCONFIGURED;   /* last applied, service task only */
/* The newest status the link reported, written by the link task. The link reports on change only,
 * so a post that was dropped would lose the edge for good; the service task compares this with
 * s_link_status on every pass and applies the difference (WR-04). */
static volatile ma_ha_link_status_t s_link_latest = MA_LINK_UNCONFIGURED;
static volatile bool s_link_reported;   /* the link has reported at least once */
static volatile int8_t s_cam_latest = -1;  /* newest camera stream state posted: -1 none (review CR-02) */
static volatile int8_t s_cons_latest = -1; /* newest prompt ask posted: -1 none; a dropped post is healed by sync_cons() */
static int8_t s_cons_applied = -1;
static int8_t s_cam_applied = -1;          /* the state the hub has; a dropped post is healed by sync_cam() */
static bool s_link_applied;             /* s_link_status holds a reported value */
static uint32_t s_stt_id, s_conv_id, s_tts_id, s_run_cmd;
static char s_mime[MA_HA_MIME_MAX];

static bool s_capturing;
static bool s_sink_active;
static int s_sink_fails;

static struct {
    bool active;
    bool report;
    ma_tone_id_t id;
    uint32_t start_ms;
    int32_t dur_ms;
} s_tone;
static bool s_tone_started;

static volatile uint32_t s_play_turn;
static bool s_play_active;
static bool s_play_finishing;
static uint32_t s_finish_ms;

static ma_voice_turn_state_t s_prev_state = MA_VOICE_IDLE;
static bool s_prev_in_turn;   /* the last in_turn edge sent to the hub (plan 04-14) */
static uint32_t s_last_tick_ms;

static int s_vol_latest = 80;
static int s_last_persisted = -1;
static uint32_t s_dropped_in;
static uint32_t s_dropped_logged;
static uint32_t s_turn_tools;   /* agent tool lines delivered to the core in the running turn (MAAGENT line) */

static uint32_t now_ms(void)
{
    return (uint32_t)(esp_timer_get_time() / 1000);
}

/* ---- posting ---- */

static bool post(const in_t *in, TickType_t wait)
{
    if (s_q == NULL) {
        return false;
    }
    if (xQueueSend(s_q, in, wait) != pdTRUE) {
        s_dropped_in++;
        return false;
    }
    return true;
}

bool ma_voice_post_screen_request(void)
{
    in_t in = {.kind = IN_SCREEN};
    return post(&in, 0);
}

void ma_voice_post_consent_ask(bool ask)
{
    s_cons_latest = ask ? 1 : 0;   /* before the post, like the camera state */
    in_t in = {.kind = IN_CONSENT_ASK, .flag = ask};
    (void)post(&in, pdMS_TO_TICKS(20));
}

void ma_voice_post_consent_answer(bool allow)
{
    in_t in = {.kind = IN_CONSENT_ANSWER, .flag = allow};
    (void)post(&in, pdMS_TO_TICKS(100));   /* a deliberate tap: wait a little rather than lose it */
}

void ma_voice_post_tap(void)
{
    in_t in = {.kind = IN_TAP};
    if (!post(&in, 0)) {
#if CONFIG_MA_TOUCH_TRACE
        ESP_LOGW(TAG, "MATOUCH tap dropped: voice queue full");  /* R1 diagnosis; a tap is rare */
#endif
    }
}

static void slot_release(msg_slot_t *slot);

/* ---- hub posts (plan 04-14): any task, copy and return, never call a core from here ---- */

void ma_voice_post_timer_event(const ma_timer_evt_t *e)
{
    msg_slot_t *slot = NULL;
    if (e == NULL || s_free == NULL || xQueueReceive(s_free, &slot, pdMS_TO_TICKS(20)) != pdTRUE) {
        s_dropped_in++;
        return;
    }
    slot->timer = *e;
    in_t in = {.kind = IN_TIMER, .slot = slot};
    if (!post(&in, pdMS_TO_TICKS(20))) {
        slot_release(slot);
    }
}

void ma_voice_post_announce_ready(uint32_t id, uint32_t rate, uint32_t samples)
{
    in_t in = {.kind = IN_ANN_READY, .turn = id, .val = (int)rate, .arg = samples};
    if (!post(&in, pdMS_TO_TICKS(100))) {
        ma_voice_sat_release_unposted(id);   /* the pool slot must never be left held */
    }
}

void ma_voice_post_announce_cancel(uint32_t id)
{
    in_t in = {.kind = IN_ANN_CANCEL, .turn = id};
    (void)post(&in, pdMS_TO_TICKS(100));
}

void ma_voice_post_feed_result(uint32_t id, bool ok)
{
    in_t in = {.kind = IN_ANN_FEED, .turn = id, .flag = ok};
    (void)post(&in, pdMS_TO_TICKS(200));   /* the hub's watchdog ends an announcement whose report is lost */
}

static void post_pres(ma_voice_sat_pres_t kind, bool open)
{
    in_t in = {.kind = IN_PRES, .val = (int)kind, .flag = open};
    (void)post(&in, pdMS_TO_TICKS(20));
}

void ma_voice_post_presence_wake(void)
{
    post_pres(MA_SAT_PRES_WAKE, false);
}

void ma_voice_post_presence_clear(void)
{
    post_pres(MA_SAT_PRES_CLEAR, false);
}

void ma_voice_post_camera_stream(bool open)
{
    s_cam_latest = open ? 1 : 0;   /* before the post: a dropped post is healed by sync_cam() */
    post_pres(MA_SAT_PRES_CAMERA, open);
}

static void cfg_cb(void *ctx)
{
    (void)ctx;
    in_t in = {.kind = IN_CFG};
    (void)post(&in, pdMS_TO_TICKS(20));
}

void ma_voice_post_mute(bool muted)
{
    in_t in = {.kind = IN_MUTE, .flag = muted};
    (void)post(&in, 0);
}

void ma_voice_post_volume(int pct, bool final)
{
    in_t in = {.kind = IN_VOLUME, .flag = final, .val = pct};
    (void)post(&in, pdMS_TO_TICKS(20));
}

static void slot_release(msg_slot_t *slot)
{
    if (slot != NULL) {
        (void)xQueueSend(s_free, &slot, 0);
    }
}

/* ---- callbacks from other tasks: copy and post ---- */

static void on_status(ma_ha_link_status_t status, void *ctx)
{
    (void)ctx;
    s_link_latest = status;   /* before the post: a dropped post is healed by sync_link() */
    s_link_reported = true;
    in_t in = {.kind = IN_STATUS, .val = (int)status};
    (void)post(&in, pdMS_TO_TICKS(50));
}

static void on_message(const ma_ha_msg_t *m, const char *json, size_t len, void *ctx)
{
    (void)ctx;
    msg_slot_t *slot = NULL;
    /* A short wait lets the service task free a slot after a burst of four messages; a message is
     * dropped only when it stays busy (counted, and logged at the turn end). */
    if (m == NULL || xQueueReceive(s_free, &slot, pdMS_TO_TICKS(50)) != pdTRUE) {
        s_dropped_in++;
        return;
    }
    memset(slot, 0, offsetof(msg_slot_t, conv));
    slot->id = m->id;
    slot->kind = (int)m->kind;
    slot->event = (int)m->event;
    slot->success = m->success;
    slot->handler_id = m->handler_id;
    strlcpy(slot->error_code, m->error_code, sizeof slot->error_code);
    if (m->kind == MA_HA_MSG_EVENT && m->event == MA_HA_EV_STT_END) {
        strlcpy(slot->text, m->text, sizeof slot->text);
    }
    if (m->kind == MA_HA_MSG_EVENT && m->event == MA_HA_EV_TTS_END) {
        strlcpy(slot->url, m->url, sizeof slot->url);
        strlcpy(slot->mime, m->mime, sizeof slot->mime);
    }
    if (m->kind == MA_HA_MSG_RESULT && m->success && json != NULL) {
        slot->has_conv = (ma_ha_parse_conversation(json, len, &slot->conv) == 0);
    }
    in_t in = {.kind = IN_MSG, .slot = slot};
    if (!post(&in, pdMS_TO_TICKS(50))) {
        slot_release(slot);
    }
}

/* HA-06 (D-21): a prompt in HA's question helper. Runs on the link task: copy into a pool slot and post.
 * When that cannot be done the HA script must not wait on a prompt the device will never speak, so the
 * answer is written empty at once (the link's lock is recursive: a callback may send). */
static void on_question(const char *prompt, void *ctx)
{
    (void)ctx;
    msg_slot_t *slot = NULL;
    if (prompt == NULL || s_free == NULL || xQueueReceive(s_free, &slot, pdMS_TO_TICKS(50)) != pdTRUE) {
        s_dropped_in++;
        (void)ma_ha_link_send_answer("");
        return;
    }
    memset(slot, 0, offsetof(msg_slot_t, conv));
    strlcpy(slot->text, prompt, sizeof slot->text);
    in_t in = {.kind = IN_QUESTION, .slot = slot};
    if (!post(&in, pdMS_TO_TICKS(50))) {
        memset(slot->text, 0, sizeof slot->text);
        slot_release(slot);
        (void)ma_ha_link_send_answer("");
    }
}

static void player_cb(ma_vplay_evt_t evt)
{
    in_t in = {.kind = IN_PLAY, .val = (int)evt, .turn = s_play_turn};
    (void)post(&in, pdMS_TO_TICKS(20));
}

/* ---- callbacks from the ma_agent worker: copy into a pool slot, post, never block ---- */

/* Explicit maps, never a numeric copy: the enums are different types with different order (Pitfall 14).
 * An unknown value maps to the safe end of the range. */
static ma_voice_error_t map_agent_err(ma_agent_err_t err)
{
    switch (err) {
    case MA_AGENT_ERR_NO_KEY:       return MA_VOICE_ERR_AGENT_NO_KEY;
    case MA_AGENT_ERR_KEY_REJECTED: return MA_VOICE_ERR_AGENT_KEY_REJECTED;
    case MA_AGENT_ERR_TIMEOUT:      return MA_VOICE_ERR_AGENT_TIMEOUT;
    case MA_AGENT_ERR_UNREACHABLE:
    case MA_AGENT_OK:
    default:                        return MA_VOICE_ERR_AGENT_UNREACHABLE;
    }
}

static ma_voice_tool_kind_t map_tool_kind(ma_ha_line_kind_t kind)
{
    switch (kind) {
    case MA_HA_LINE_READ:    return MA_VOICE_TOOL_READ;
    case MA_HA_LINE_CONTROL: return MA_VOICE_TOOL_CONTROL;
    case MA_HA_LINE_BLOCKED: return MA_VOICE_TOOL_BLOCKED;
    case MA_HA_LINE_FAILED:
    default:                 return MA_VOICE_TOOL_FAILED;
    }
}

static msg_slot_t *agent_slot(void)
{
    msg_slot_t *slot = NULL;
    if (s_free == NULL || xQueueReceive(s_free, &slot, 0) != pdTRUE) {
        s_dropped_in++;   /* a full pool drops the item; the core's brain timeout still ends the turn */
        return NULL;
    }
    memset(slot, 0, offsetof(msg_slot_t, conv));
    return slot;
}

static void agent_post(in_kind_t kind, uint32_t turn, int val, msg_slot_t *slot)
{
    in_t in = {.kind = kind, .turn = turn, .val = val, .slot = slot};
    if (!post(&in, 0)) {
        slot_release(slot);
    }
}

static void on_agent_reply_cb(uint32_t turn_id, const char *text, void *ctx)
{
    (void)ctx;
    msg_slot_t *slot = agent_slot();
    if (slot == NULL) {
        return;
    }
    strlcpy(slot->text, text != NULL ? text : "", sizeof slot->text);   /* cut at MA_VOICE_TEXT_MAX (same cap) */
    agent_post(IN_AGENT_REPLY, turn_id, 0, slot);
}

static void on_agent_error_cb(uint32_t turn_id, ma_agent_err_t err, void *ctx)
{
    (void)ctx;
    agent_post(IN_AGENT_ERROR, turn_id, (int)map_agent_err(err), NULL);
}

static void on_agent_tool_cb(uint32_t turn_id, const ma_ha_line_t *line, void *ctx)
{
    (void)ctx;
    if (line == NULL) {
        return;
    }
    msg_slot_t *slot = agent_slot();
    if (slot == NULL) {
        return;
    }
    slot->tool.kind = map_tool_kind(line->kind);
    strlcpy(slot->tool.name, line->name, sizeof slot->tool.name);
    strlcpy(slot->tool.outcome, line->outcome, sizeof slot->tool.outcome);
    agent_post(IN_AGENT_TOOL, turn_id, 0, slot);
}

static void vol_timer_cb(void *arg)
{
    (void)arg;
    in_t in = {.kind = IN_VOL_PERSIST};
    (void)post(&in, 0);
}

static void priv_timer_cb(void *arg)
{
    (void)arg;
    in_t in = {.kind = IN_MAPRIV};
    (void)post(&in, 0);
}

#if CONFIG_ESP_BOARD_DEV_BUTTON_SUPPORT
static void button_up_cb(void *button_handle, void *user_data)
{
    (void)user_data;
    if (iot_button_get_pressed_time((button_handle_t)button_handle) < PRESS_MAX_MS) {
        in_t in = {.kind = IN_PRESS};
        (void)post(&in, 0);
    }
}

static esp_err_t bind_button(void)
{
    dev_button_handles_t *buttons = NULL;
    esp_err_t err = esp_board_manager_init_device_by_name("button_ai");
    if (err != ESP_OK) {
        return err;
    }
    err = esp_board_manager_get_device_handle("button_ai", (void **)&buttons);
    if (err != ESP_OK) {
        return err;
    }
    if (buttons == NULL || buttons->num_buttons == 0 || buttons->button_handles[0] == NULL) {
        return ESP_ERR_NOT_FOUND;
    }
    return iot_button_register_cb(buttons->button_handles[0], BUTTON_PRESS_UP, NULL, button_up_cb, NULL);
}
#else
static esp_err_t bind_button(void)
{
    return ESP_ERR_NOT_SUPPORTED;
}
#endif

/* ---- pending internal events (applied by pump() after the current actions ran) ---- */

static void pend_evt(ma_voice_evt_kind_t kind, const char *code)
{
    if (s_npend < PEND_MAX) {
        s_pend[s_npend++] = (pend_t){.is_tone = false, .kind = kind, .code = code};
    } else {
        s_dropped_in++;
        ESP_LOGW(TAG, "pending event dropped (kind %d)", (int)kind);   /* IN-04 */
    }
}

static void pend_agent_error(ma_voice_error_t err)
{
    if (s_npend < PEND_MAX) {
        s_pend[s_npend++] = (pend_t){.is_tone = false, .kind = MA_VOICE_EVT_AGENT_ERROR, .err = err};
    } else {
        s_dropped_in++;
        ESP_LOGW(TAG, "pending agent error dropped");   /* IN-04 */
    }
}

static void pend_tone_done(ma_tone_id_t tone)
{
    if (s_npend < PEND_MAX) {
        s_pend[s_npend++] = (pend_t){.is_tone = true, .tone = tone};
    } else {
        s_dropped_in++;
        ESP_LOGW(TAG, "pending tone-done dropped (tone %d)", (int)tone);   /* IN-04 */
    }
}

/* ---- logs ---- */

/* One formatted MALAT or MAPRIV line: counts, codes and times only. */
static void log_line(const char *line)
{
    ESP_LOG_LEVEL(ESP_LOG_INFO, TAG, "%s", line);
}

static void log_mapriv(void)
{
    char line[160];
    if (ma_voice_format_mapriv(ma_voice_core_counters(s_core), (uint32_t)(esp_timer_get_time() / 1000000), line,
                               sizeof line) > 0) {
        log_line(line);
    }
}

static const char *outcome_code(ma_voice_outcome_t o)
{
    switch (o) {
    case MA_VOICE_OUTCOME_OK:                       return "ok";
    case MA_VOICE_OUTCOME_CANCEL:                   return "cancel";
    case MA_VOICE_OUTCOME_ERR_NOTHING_HEARD:        return "error_nothing_heard";
    case MA_VOICE_OUTCOME_ERR_HA_UNREACHABLE:       return "error_ha_unreachable";
    case MA_VOICE_OUTCOME_ERR_TOO_LONG:             return "error_too_long";
    case MA_VOICE_OUTCOME_ERR_PIPELINE_ERROR:       return "error_pipeline_error";
    case MA_VOICE_OUTCOME_ERR_REPLY_AUDIO_FAILED:   return "error_reply_audio_failed";
    case MA_VOICE_OUTCOME_ERR_BUSY:                 return "error_busy";
    case MA_VOICE_OUTCOME_ERR_NO_BRAIN:             return "error_no_brain";
    case MA_VOICE_OUTCOME_ERR_AGENT_NO_KEY:         return "error_agent_no_key";
    case MA_VOICE_OUTCOME_ERR_AGENT_KEY_REJECTED:   return "error_agent_key_rejected";
    case MA_VOICE_OUTCOME_ERR_AGENT_UNREACHABLE:    return "error_agent_unreachable";
    case MA_VOICE_OUTCOME_ERR_AGENT_TIMEOUT:        return "error_agent_timeout";
    case MA_VOICE_OUTCOME_ERR_HA_AI_FAILED:         return "error_ha_ai_failed";
    default:                                        return "error_unknown";
    }
}

/* One line per brain turn: codes, counts and times only, never request, reply, agent or conversation
 * text. brain_ms runs from the end of the HA conversation (the handoff) to the brain's reply, -1 when
 * the reply never came. */
static void log_maagent(const ma_voice_malat_t *m)
{
    if (m->brain != 1 && m->brain != 2) {
        return;
    }
    const long brain_ms = (m->brain_end_ms >= 0 && m->conv_end_ms >= 0) ? (long)(m->brain_end_ms - m->conv_end_ms) : -1;
    char line[160];
    const int n = snprintf(line, sizeof line, "MAAGENT turn=%lu brain=%s outcome=%s brain_ms=%ld tools=%lu dropped=%lu",
                           (unsigned long)m->turn, m->brain == 2 ? "agent" : "ha_ai", outcome_code(m->outcome), brain_ms,
                           (unsigned long)s_turn_tools, (unsigned long)s_dropped_in);
    if (n > 0 && (size_t)n < sizeof line) {
        log_line(line);
    }
}

static void after_core(void)
{
    ma_voice_turn_state_t st = ma_voice_core_state(s_core);
    if (s_prev_state == MA_VOICE_IDLE && st != MA_VOICE_IDLE) {
        ma_mem_mark("turn.start");
    }
    if (s_prev_state != MA_VOICE_IDLE && st == MA_VOICE_IDLE) {
        ma_mem_mark("turn.end");
        /* WR-03: no audio is kept after a turn. A turn that ends between END_OF_AUDIO and the
         * run-start leaves the sink with end_pending and up to 1 s in its ring, while s_sink_active
         * is already false, so the capture-closed cancel in pump() never runs. Cancel on every
         * return to IDLE, whatever the path. */
        const ma_voice_sink_t *sink = ma_voice_sink_ha();
        (void)sink->cancel(sink->ctx);
        s_sink_active = false;
        if (s_dropped_in != s_dropped_logged) {
            /* WR-04: a dropped status or message can leave a turn to its timeout; say so. */
            ESP_LOGW(TAG, "turn ended with %lu dropped inputs so far", (unsigned long)s_dropped_in);
            s_dropped_logged = s_dropped_in;
        }
    }
    s_prev_state = st;
    const bool in_turn = ma_voice_core_in_turn(s_core);
    if (in_turn != s_prev_in_turn) {
        s_prev_in_turn = in_turn;   /* before the call: the hub may run actions that call the core again */
        ma_voice_sat_turn_edge(in_turn, ma_voice_core_turn_id(s_core), now_ms());
    }
    ma_voice_malat_t m;
    while (ma_voice_core_take_malat(s_core, &m)) {
        char line[200];
        if (ma_voice_format_malat(&m, line, sizeof line) > 0) {
            log_line(line);
        }
        log_maagent(&m);
        log_mapriv();
    }
}

/* ---- action executor ---- */

static void exec_play_url(const ma_voice_action_t *a)
{
    char base[MA_HA_HOST_MAX];
    if (a->url == NULL || !ma_ha_link_get_base_url(base, sizeof base) ||
        !ma_tts_rebase(a->url, base, s_url, URL_BUF, NULL) || !ma_ha_mime_matches_ext(s_mime, s_url)) {
        pend_evt(MA_VOICE_EVT_PLAYBACK_FAILED, NULL);  /* unusable, or a type that does not match the file */
        return;
    }
    s_play_turn = a->turn_id;
    s_play_active = true;
    s_play_finishing = false;
    esp_err_t err = ma_voice_audio_play_url(s_url);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "play: %s", esp_err_to_name(err));
        s_play_active = false;
        pend_evt(MA_VOICE_EVT_PLAYBACK_FAILED, NULL);
    }
}

static void exec(const ma_voice_action_t *a, uint32_t now)
{
    uint32_t id = 0;
    switch (a->kind) {
    case MA_VOICE_ACT_PLAY_TONE: {
        int32_t d = ma_voice_audio_play_tone(a->tone);
        s_tone_started = true;
        s_tone.active = d >= 0;
        s_tone.report = true;
        s_tone.id = a->tone;
        s_tone.start_ms = now;
        s_tone.dur_ms = d;
        if (d < 0 && a->tone == MA_TONE_LISTEN) {
            pend_tone_done(MA_TONE_LISTEN);  /* the core waits for this, also when the tone failed */
        }
        break;
    }
    case MA_VOICE_ACT_OPEN_CAPTURE: {
        esp_err_t err = ma_voice_capture_open();
        if (err != ESP_OK) {
            ESP_LOGW(TAG, "capture: %s", esp_err_to_name(err));
            pend_evt(MA_VOICE_EVT_BUSY, NULL);  /* ESP_ERR_INVALID_STATE: the role is taken */
            break;
        }
        s_capturing = true;
        s_sink_fails = 0;
        const ma_voice_sink_t *sink = ma_voice_sink_ha();
        s_sink_active = sink->begin(sink->ctx, a->turn_id, MA_VOICE_RATE) == 0;
        break;
    }
    case MA_VOICE_ACT_CLOSE_CAPTURE:
        ma_voice_capture_close();
        s_capturing = false;
        break;
    case MA_VOICE_ACT_SEND_RUN_STT:
        s_conv_id = s_tts_id = 0;
        s_mime[0] = '\0';
        if (ma_ha_link_send_run_stt(&id) == ESP_OK) {
            s_stt_id = s_run_cmd = id;
        } else {
            s_stt_id = s_run_cmd = 0;
            pend_evt(MA_VOICE_EVT_RUN_ERROR, "send_failed");
        }
        break;
    case MA_VOICE_ACT_SEND_END_OF_AUDIO:
        if (s_sink_active) {
            const ma_voice_sink_t *sink = ma_voice_sink_ha();
            (void)sink->end(sink->ctx);
            s_sink_active = false;
        }
        break;
    case MA_VOICE_ACT_SEND_CONVERSATION: {
        /* D-02: step 1 (the built-in agent, no conversation id) and step 2 (a chosen agent, maybe with
         * the carried conversation id) are different link calls. */
        const bool builtin = a->agent_id == NULL || strcmp(a->agent_id, MA_ROUTER_BUILTIN_AGENT) == 0;
        const bool has_conv = a->conversation_id != NULL && a->conversation_id[0] != '\0';
        const esp_err_t cerr = (builtin && !has_conv)
                                   ? ma_ha_link_send_conversation(a->text, &id)
                                   : ma_ha_link_send_conversation_to(a->text, a->agent_id,
                                                                     has_conv ? a->conversation_id : NULL, &id);
        if (cerr == ESP_OK) {
            s_conv_id = id;
        } else {
            s_conv_id = 0;
            pend_evt(MA_VOICE_EVT_RUN_ERROR, "send_failed");
        }
        break;
    }
    case MA_VOICE_ACT_HANDOFF_AGENT:
        /* RTR-03/RTR-04: the only path to the ESP-Claw agent; the router emits it for brain Claw that is ready. */
        if (ma_agent_submit(a->turn_id, a->text) != ESP_OK) {
            pend_agent_error(MA_VOICE_ERR_AGENT_UNREACHABLE);
        }
        break;
    case MA_VOICE_ACT_CANCEL_AGENT:
        ma_agent_cancel(a->turn_id);
        break;
    case MA_VOICE_ACT_SEND_RUN_TTS:
        if (ma_ha_link_send_run_tts(a->text, &id) == ESP_OK) {
            s_tts_id = s_run_cmd = id;
        } else {
            s_tts_id = 0;
            pend_evt(MA_VOICE_EVT_RUN_ERROR, "send_failed");
        }
        break;
    case MA_VOICE_ACT_SEND_UNSUBSCRIBE:
        id = a->run_id != 0 ? a->run_id : s_run_cmd;  /* run_id 0: the run-start was not seen yet */
        if (id != 0) {
            (void)ma_ha_link_send_unsubscribe(id);
        }
        break;
    case MA_VOICE_ACT_PLAY_URL:
        exec_play_url(a);
        break;
    case MA_VOICE_ACT_STOP_PLAYBACK:
        s_play_active = false;
        s_play_finishing = false;
        s_play_turn = 0;
        ma_voice_audio_stop_player();
        break;
    case MA_VOICE_ACT_VIEW:
        ma_voice_glue_apply_view(&a->view, a->turn_id);
        break;
    case MA_VOICE_ACT_SEND_ANSWER: {
        /* D-21, D-04: exactly one per question turn; the text may be empty. Never logged. */
        const esp_err_t aerr = ma_ha_link_send_answer(a->text != NULL ? a->text : "");
        if (aerr != ESP_OK) {
            ESP_LOGW(TAG, "q_out send failed: %s", esp_err_to_name(aerr));
        }
        break;
    }
    default:
        break;
    }
}

/* Drain the core's actions, run them, then feed back what they produced, until nothing is left. */
static void pump(void)
{
    for (int round = 0; round < 8; round++) {
        size_t n = ma_voice_core_take_actions(s_core, s_acts, MA_VOICE_ACTIONS_MAX);
        if (n == 0 && s_npend == 0) {
            break;
        }
        const uint32_t now = now_ms();
        for (size_t i = 0; i < n; i++) {
            exec(&s_acts[i], now);
        }
        if (s_sink_active && !s_capturing) {
            const ma_voice_sink_t *sink = ma_voice_sink_ha();
            (void)sink->cancel(sink->ctx);  /* capture closed without an end of audio: drop the stream */
            s_sink_active = false;
        }
        pend_t loc[PEND_MAX];
        size_t np = s_npend;
        memcpy(loc, s_pend, np * sizeof loc[0]);
        s_npend = 0;
        for (size_t i = 0; i < np; i++) {
            if (loc[i].is_tone) {
                ma_voice_core_tone_done(s_core, loc[i].tone, now);
            } else {
                ma_voice_evt_t e;
                memset(&e, 0, sizeof e);
                e.turn_id = ma_voice_core_turn_id(s_core);
                e.kind = loc[i].kind;
                e.code = loc[i].code;
                e.error = loc[i].err;
                ma_voice_core_event(s_core, &e, now);
                if (e.kind == MA_VOICE_EVT_PLAYBACK_STARTED) {
                    ma_voice_sat_turn_playback(true, e.turn_id, now);
                } else if (e.kind == MA_VOICE_EVT_PLAYBACK_DONE || e.kind == MA_VOICE_EVT_PLAYBACK_FAILED) {
                    ma_voice_sat_turn_playback(false, e.turn_id, now);
                }
            }
        }
    }
    after_core();
}

/* ---- inputs ---- */

static void refresh_eos(void)
{
    if (ma_voice_core_state(s_core) != MA_VOICE_IDLE) {
        return;  /* a turn keeps the mode it started with */
    }
    ma_ha_cfg_view_t v;
    if (ma_ha_cfg_get(&v) == ESP_OK) {
        s_core->cfg.eos_mode = v.eos == MA_HA_EOS_QUICK ? MA_EOS_QUICK : MA_EOS_DEFAULT;
    }
}

static ma_brain_t map_brain(ma_ha_brain_t b)
{
    switch (b) {
    case MA_HA_BRAIN_CLAW: return MA_BRAIN_CLAW;
    case MA_HA_BRAIN_HA:   return MA_BRAIN_HA;
    case MA_HA_BRAIN_OFF:  return MA_BRAIN_OFF;
    case MA_HA_BRAIN_AUTO:
    default:               return MA_BRAIN_AUTO;
    }
}

/* D-02, D-09, RTR-04: the brain config of THIS press, so a save takes effect on the next press with no
 * reconnect. The core applies it from the press that follows (a running turn keeps its own). */
static void refresh_brain(void)
{
    if (ma_voice_core_state(s_core) != MA_VOICE_IDLE) {
        return;
    }
    ma_ha_cfg_view_t v;
    char auto_id[MA_HA_CFG_AGENT_CAP];
    char first_id[MA_HA_CFG_AGENT_CAP];
    auto_id[0] = '\0';
    first_id[0] = '\0';
    ma_router_cfg_t rc = {0};
    const ma_router_cfg_t *use = NULL;   /* unreadable config: no brain (Off), never a hang */
    if (ma_ha_cfg_get(&v) == ESP_OK) {
        if (ma_ha_link_auto_agent(auto_id, sizeof auto_id) != ESP_OK) {
            auto_id[0] = '\0';
        }
        /* WR-03: brain "ha" with no agent saved means the first agent HA lists */
        if (ma_ha_link_first_agent(first_id, sizeof first_id) != ESP_OK) {
            first_id[0] = '\0';
        }
        rc.brain = map_brain(v.brain);
        rc.ha_agent_id = v.brain_agent;
        rc.auto_agent_id = auto_id;
        rc.first_agent_id = first_id;
        rc.claw_ready = ma_agent_ready() == MA_AGENT_READY;
        use = &rc;
    }
    ma_voice_core_set_brain(s_core, use);   /* copies the ids */
}

/* A cancel must not leave the old tone playing: no new tone came out of it, so flush the track. */
static void drop_stale_tone(bool was_active)
{
    if (was_active && !s_tone_started && ma_voice_core_state(s_core) == MA_VOICE_IDLE) {
        ma_voice_audio_flush();
        s_tone.active = false;
    }
}

static void handle_msg(const msg_slot_t *m)
{
    if (ma_voice_core_state(s_core) == MA_VOICE_IDLE) {
        return;
    }
    const uint32_t turn = ma_voice_core_turn_id(s_core);
    ma_voice_evt_t e;
    memset(&e, 0, sizeof e);
    e.turn_id = turn;
    const bool ours_stt = s_stt_id != 0 && m->id == s_stt_id;
    const bool ours_tts = s_tts_id != 0 && m->id == s_tts_id;
    if (m->kind == MA_HA_MSG_RESULT) {
        if (s_conv_id != 0 && m->id == s_conv_id) {
            if (m->success && m->has_conv) {
                e.kind = MA_VOICE_EVT_CONV_RESULT;
                e.speech = m->conv.speech;
                e.response_type = m->conv.response_type;
                e.code = m->conv.code;
                e.conversation_id = m->conv.conversation_id;
            } else {
                e.kind = MA_VOICE_EVT_RUN_ERROR;
                e.code = "conversation";
            }
        } else if ((ours_stt || ours_tts) && !m->success) {
            e.kind = MA_VOICE_EVT_RUN_ERROR;
            e.code = m->error_code;
        } else {
            return;
        }
    } else if (m->kind == MA_HA_MSG_EVENT && (ours_stt || ours_tts)) {
        e.run_id = m->id;
        switch ((ma_ha_event_kind_t)m->event) {
        case MA_HA_EV_RUN_START:
            e.kind = MA_VOICE_EVT_RUN_STARTED;
            e.handler_id = m->handler_id;
            if (ours_stt) {
                ma_voice_sink_ha_set_handler(turn, m->handler_id);
            }
            break;
        case MA_HA_EV_STT_VAD_END:
            e.kind = MA_VOICE_EVT_VAD_END;
            break;
        case MA_HA_EV_STT_END:
            e.kind = MA_VOICE_EVT_STT_TEXT;
            e.text = m->text;
            break;
        case MA_HA_EV_RUN_END:
            e.kind = MA_VOICE_EVT_RUN_END;
            break;
        case MA_HA_EV_ERROR:
            e.kind = MA_VOICE_EVT_RUN_ERROR;
            e.code = m->error_code;
            break;
        case MA_HA_EV_TTS_END:
            if (!ours_tts) {
                return;
            }
            strlcpy(s_mime, m->mime, sizeof s_mime);
            e.kind = MA_VOICE_EVT_TTS_URL;
            e.url = m->url;
            break;
        default:
            return;
        }
    } else {
        return;
    }
    ma_voice_core_event(s_core, &e, now_ms());
    pump();
}

/* An agent reply, error or tool line goes to the core under the turn id it was submitted with; the
 * core's fence drops a late one (and counts it), so nothing is checked here. */
static void handle_agent(const in_t *in)
{
    ma_voice_evt_t e;
    memset(&e, 0, sizeof e);
    e.turn_id = in->turn;
    switch ((in_kind_t)in->kind) {
    case IN_AGENT_REPLY:
        e.kind = MA_VOICE_EVT_AGENT_REPLY;
        e.text = in->slot != NULL ? in->slot->text : "";
        break;
    case IN_AGENT_ERROR:
        e.kind = MA_VOICE_EVT_AGENT_ERROR;
        e.error = (ma_voice_error_t)in->val;
        break;
    case IN_AGENT_TOOL:
        if (in->slot == NULL) {
            return;
        }
        e.kind = MA_VOICE_EVT_AGENT_TOOL;
        e.tool = &in->slot->tool;
        if (ma_voice_core_state(s_core) != MA_VOICE_IDLE && in->turn == ma_voice_core_turn_id(s_core)) {
            s_turn_tools++;
        }
        break;
    default:
        return;
    }
    ma_voice_core_event(s_core, &e, now_ms());
    pump();
    slot_release(in->slot);
}

static void handle_volume(const in_t *in)
{
    esp_err_t err = app_settings_service_set_volume(s_settings, in->val, false);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "volume: %s", esp_err_to_name(err));
    }
    s_vol_latest = in->val;
    (void)esp_timer_stop(s_vol_timer);
    if (!in->flag) {
        return;  /* dragging: applied live, saved on release */
    }
    (void)esp_timer_start_once(s_vol_timer, VOLUME_DEBOUNCE_US);
    if (ma_voice_core_state(s_core) == MA_VOICE_IDLE) {
        (void)ma_voice_audio_play_tone(MA_TONE_LISTEN);  /* preview at the new volume; the core is not told */
    }
}

static void handle_volume_persist(void)
{
    if (s_vol_latest == s_last_persisted) {
        return;  /* released twice at the same value: one write */
    }
    esp_err_t err = app_settings_service_set_volume(s_settings, s_vol_latest, true);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "volume save: %s", esp_err_to_name(err));  /* keep the value for the session, show nothing */
        return;
    }
    s_last_persisted = s_vol_latest;
}

static ma_voice_glue_link_t glue_link(ma_ha_link_status_t s)
{
    switch (s) {
    case MA_LINK_UNCONFIGURED: return MA_GLUE_LINK_UNCONFIGURED;
    case MA_LINK_WIFI_DOWN:    return MA_GLUE_LINK_WIFI_DOWN;
    case MA_LINK_UP:           return MA_GLUE_LINK_UP;
    case MA_LINK_AUTH_FAILED:  return MA_GLUE_LINK_AUTH_FAILED;
    case MA_LINK_CONNECTING:
    case MA_LINK_HA_DOWN:
    default:                   return MA_GLUE_LINK_HA_DOWN;
    }
}

/* Apply the newest link status if it differs from the one the core has (WR-04). Idempotent. */
static void sync_link(void)
{
    if (!s_link_reported) {
        return;   /* nothing known yet: keep the core's and the face's boot defaults */
    }
    const ma_ha_link_status_t latest = s_link_latest;
    if (s_link_applied && latest == s_link_status) {
        return;
    }
    s_link_applied = true;
    s_link_status = latest;
    ma_voice_core_set_link(s_core, s_link_status == MA_LINK_UP, now_ms());
    pump();
    ma_voice_glue_set_link(glue_link(s_link_status), ma_voice_core_turn_id(s_core));
    refresh_eos();
}

/* The hub's two ways back into the voice core (plan 04-14): the Phase 3 press and tap handling, unchanged. */
static void hub_press(uint32_t now)
{
    const bool was_active = ma_voice_core_state(s_core) != MA_VOICE_IDLE;
    if (!was_active) {
        s_turn_tools = 0;
    }
    refresh_eos();
    refresh_brain();
    ma_voice_core_press(s_core, now);
    pump();
    drop_stale_tone(was_active);
}

/* The hub's question ops (plan 04-15): the arbiter started a question item. */
static bool hub_ask(const char *prompt, uint32_t now)
{
    s_turn_tools = 0;
    refresh_eos();
    const bool ok = ma_voice_core_ha_ask(s_core, prompt, now);
    pump();   /* the voice edge inside it hands the arbiter over (ma_arb_voice, never item_done first) */
    return ok;
}

static void hub_answer_empty(uint32_t now)
{
    (void)now;
    (void)ma_ha_link_send_answer("");
}

static void hub_pass(bool press, uint32_t now)
{
    if (press) {
        hub_press(now);
        return;
    }
    const bool was_active = ma_voice_core_state(s_core) != MA_VOICE_IDLE;
    ma_voice_core_tap(s_core, now);
    pump();
    drop_stale_tone(was_active);
}

static void handle(const in_t *in)
{
    const uint32_t now = now_ms();
    const bool was_active = ma_voice_core_state(s_core) != MA_VOICE_IDLE;
    s_tone_started = false;
    switch ((in_kind_t)in->kind) {
    case IN_PRESS:
        ma_voice_sat_input(true, now);   /* power stage, then the arbiter, which starts the turn */
        break;
    case IN_TAP:
        ma_voice_sat_input(false, now);
        break;
    case IN_MUTE:
        ma_voice_core_set_mute(s_core, in->flag, now);
        pump();
        drop_stale_tone(was_active);
        break;
    case IN_VOLUME:
        handle_volume(in);
        break;
    case IN_STATUS:
        sync_link();
        break;
    case IN_MSG:
        if (in->slot != NULL) {
            handle_msg(in->slot);
            slot_release(in->slot);
        }
        break;
    case IN_PLAY:
        if (!s_play_active || in->turn != s_play_turn) {
            break;
        }
        if (in->val == MA_VPLAY_STARTED) {
            pend_evt(MA_VOICE_EVT_PLAYBACK_STARTED, NULL);
        } else if (in->val == MA_VPLAY_FAILED) {
            s_play_active = false;
            pend_evt(MA_VOICE_EVT_PLAYBACK_FAILED, NULL);
        } else {
            s_play_finishing = true;
            s_finish_ms = now;
        }
        pump();
        break;
    case IN_VOL_PERSIST:
        handle_volume_persist();
        break;
    case IN_MAPRIV:
        log_mapriv();
        break;
    case IN_AGENT_REPLY:
    case IN_AGENT_ERROR:
    case IN_AGENT_TOOL:
        handle_agent(in);
        break;
    case IN_TIMER:
        if (in->slot != NULL) {
            ma_voice_sat_timer_event(&in->slot->timer, now);
            slot_release(in->slot);
        }
        break;
    case IN_ANN_READY:
        ma_voice_sat_announce_ready(in->turn, (uint32_t)in->val, in->arg, now);
        break;
    case IN_ANN_CANCEL:
        ma_voice_sat_announce_cancel(in->turn, now);
        break;
    case IN_ANN_FEED:
        ma_voice_sat_feed_result(in->turn, in->flag, now);
        break;
    case IN_CFG:
        ma_voice_sat_cfg_changed(now);
        break;
    case IN_PRES:
        if ((ma_voice_sat_pres_t)in->val == MA_SAT_PRES_CAMERA) {
            s_cam_applied = in->flag ? 1 : 0;
        }
        ma_voice_sat_presence((ma_voice_sat_pres_t)in->val, in->flag, now);
        break;
    case IN_SCREEN:
        ma_voice_sat_screen_request(now);
        break;
    case IN_CONSENT_ASK:
        s_cons_applied = in->flag ? 1 : 0;
        ma_voice_sat_consent_ask(in->flag, now);
        break;
    case IN_CONSENT_ANSWER:
        ma_voice_sat_consent_answer(in->flag, now);
        break;
    case IN_QUESTION:
        if (in->slot != NULL) {
            ma_voice_sat_question(in->slot->text, now);
            memset(in->slot->text, 0, sizeof in->slot->text);   /* the pool slot keeps no prompt */
            slot_release(in->slot);
        }
        break;
    }
}

/* ---- periodic work between inputs ---- */

/* Apply the newest camera stream state if the hub missed it (a dropped IN_PRES post). Idempotent. */
static void sync_cam(void)
{
    const int8_t latest = s_cam_latest;
    if (latest < 0 || latest == s_cam_applied) {
        return;
    }
    s_cam_applied = latest;
    ma_voice_sat_presence(MA_SAT_PRES_CAMERA, latest == 1, now_ms());
}

/* Same for the prompt ask: apply the newest one if its post was dropped. Idempotent. */
static void sync_cons(void)
{
    const int8_t latest = s_cons_latest;
    if (latest < 0 || latest == s_cons_applied) {
        return;
    }
    s_cons_applied = latest;
    ma_voice_sat_consent_ask(latest == 1, now_ms());
}

static void periodic(void)
{
    sync_link();
    sync_cam();
    sync_cons();
    uint32_t now = now_ms();

    for (int i = 0; i < 8 && s_capturing; i++) {
        const int16_t *f = ma_voice_capture_read_frame();
        if (f == NULL) {
            break;
        }
        now = now_ms();
        const bool forward = ma_voice_core_frame(s_core, f, MA_VOICE_FRAME_SAMPLES, now);
        if (forward && s_sink_active) {
            const ma_voice_sink_t *sink = ma_voice_sink_ha();
            if (sink->write(sink->ctx, f, MA_VOICE_FRAME_SAMPLES) < 0) {
                if (++s_sink_fails == SINK_FAILS_MAX) {
                    pend_evt(MA_VOICE_EVT_RUN_ERROR, "audio_send");  /* the sink does not end the turn itself */
                }
            } else {
                s_sink_fails = 0;
            }
        }
        pump();  /* after the frame was written: the last frame belongs to the stream */
    }

    ma_voice_sat_tick(now_ms());

    now = now_ms();
    if (ma_voice_core_state(s_core) != MA_VOICE_IDLE && now - s_last_tick_ms >= 20) {
        s_last_tick_ms = now;
        s_tone_started = false;
        ma_voice_core_tick(s_core, now);
        pump();
    }

    if (s_tone.active) {
        const uint32_t elapsed = now - s_tone.start_ms;
        if (elapsed >= (uint32_t)s_tone.dur_ms &&
            (ma_voice_audio_track_drained() || elapsed >= (uint32_t)s_tone.dur_ms + TONE_GRACE_MS)) {
            s_tone.active = false;
            if (s_tone.report) {
                pend_tone_done(s_tone.id);  /* the track's queue is empty: the tone has played */
                pump();
            }
        }
    }

    if (s_play_active && s_play_finishing && now - s_finish_ms >= PLAY_DONE_HOLD_MS &&
        ma_voice_audio_track_drained()) {
        s_play_active = false;
        pend_evt(MA_VOICE_EVT_PLAYBACK_DONE, NULL);
        pump();
    }
}

static void service_task(void *arg)
{
    (void)arg;
    in_t in;
    for (;;) {
        const bool busy = s_capturing || s_tone.active || s_play_active ||
                          ma_voice_core_state(s_core) != MA_VOICE_IDLE;
        if (xQueueReceive(s_q, &in, pdMS_TO_TICKS(busy ? 10 : 200)) == pdTRUE) {
            handle(&in);
            while (xQueueReceive(s_q, &in, 0) == pdTRUE) {
                handle(&in);
            }
        }
        periodic();
    }
}

/* ---- start ---- */

static void *psram_calloc(size_t n, size_t size)
{
    void *p = heap_caps_calloc(n, size, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    return p != NULL ? p : calloc(n, size);
}

esp_err_t ma_voice_service_start(app_settings_service_handle_t settings)
{
    if (s_started) {
        return ESP_ERR_INVALID_STATE;
    }
    if (settings == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    ma_mem_mark("voice.pre");
    s_settings = settings;
    esp_err_t first_err = ESP_OK;

    s_core = psram_calloc(1, sizeof *s_core);
    s_slots = psram_calloc(SLOT_COUNT, sizeof *s_slots);
    s_url = psram_calloc(1, URL_BUF);
    s_q = xQueueCreate(QUEUE_LEN, sizeof(in_t));
    s_free = xQueueCreate(SLOT_COUNT, sizeof(msg_slot_t *));
    if (s_core == NULL || s_slots == NULL || s_url == NULL || s_q == NULL || s_free == NULL) {
        ESP_LOGE(TAG, "start: out of memory");
        return ESP_ERR_NO_MEM;
    }
    for (int i = 0; i < SLOT_COUNT; i++) {
        msg_slot_t *slot = &s_slots[i];
        (void)xQueueSend(s_free, &slot, 0);
    }

    esp_err_t err = ma_ha_cfg_init();
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "cfg: %s", esp_err_to_name(err));
    }
    ma_voice_core_cfg_t cfg;
    ma_voice_core_cfg_default(&cfg);
    ma_ha_cfg_view_t v;
    if (ma_ha_cfg_get(&v) == ESP_OK && v.eos == MA_HA_EOS_QUICK) {
        cfg.eos_mode = MA_EOS_QUICK;
    }
    ma_voice_core_init(s_core, &cfg);
    static const ma_voice_sat_ops_t hub_ops = {.start_turn = hub_press, .pass = hub_pass,
                                                .ask = hub_ask, .answer_empty = hub_answer_empty};
    ma_voice_sat_init(&hub_ops, now_ms());
    if (ma_ha_cfg_add_change_cb(cfg_cb, NULL) != ESP_OK) {
        ESP_LOGW(TAG, "cfg callback slot");
    }

    (void)ma_voice_sink_ha_init();
    err = ma_voice_glue_init();
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "face glue: %s", esp_err_to_name(err));
        first_err = err;
    }
    err = ma_voice_audio_start(player_cb);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "audio: %s", esp_err_to_name(err));
        if (first_err == ESP_OK) {
            first_err = err;
        }
    }

    /* D-18b: the restored volume goes to the strip; mute always starts off and is never stored. */
    app_settings_snapshot_t *snap = calloc(1, sizeof *snap);
    int vol = 80;
    if (snap != NULL && app_settings_service_get_snapshot(settings, snap) == ESP_OK) {
        vol = snap->volume;
    }
    free(snap);
    s_vol_latest = s_last_persisted = vol;
    ma_voice_glue_set_volume(vol);
    ma_voice_glue_set_muted(false);

    const esp_timer_create_args_t vol_args = {.callback = vol_timer_cb, .name = "ma_voice_vol"};
    const esp_timer_create_args_t priv_args = {.callback = priv_timer_cb, .name = "ma_voice_priv"};
    if (esp_timer_create(&vol_args, &s_vol_timer) != ESP_OK || esp_timer_create(&priv_args, &s_priv_timer) != ESP_OK) {
        ESP_LOGE(TAG, "start: timers");
        return ESP_ERR_NO_MEM;
    }

    BaseType_t created = pdFAIL;
#if CONFIG_FREERTOS_TASK_CREATE_ALLOW_EXT_MEM
    created = xTaskCreatePinnedToCoreWithCaps(service_task, "ma_voice", SERVICE_STACK, NULL, SERVICE_PRIO, NULL,
                                              tskNO_AFFINITY, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
#endif
    if (created != pdPASS) {
        created = xTaskCreate(service_task, "ma_voice", SERVICE_STACK, NULL, SERVICE_PRIO, NULL);
    }
    if (created != pdPASS) {
        ESP_LOGE(TAG, "start: no task");
        return ESP_ERR_NO_MEM;
    }
    s_started = true;

    /* RTR-03: the agent callbacks only copy and post to the queue; this runs after app_claw_start in main. */
    static const ma_agent_cbs_t agent_cbs = {
        .on_reply = on_agent_reply_cb, .on_error = on_agent_error_cb, .on_tool = on_agent_tool_cb, .ctx = NULL};
    err = ma_agent_start(&agent_cbs);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "agent: %s", esp_err_to_name(err));
        if (first_err == ESP_OK) {
            first_err = err;
        }
    }

    static const ma_ha_link_cbs_t link_cbs = {.on_status = on_status, .on_message = on_message,
                                           .on_question = on_question, .ctx = NULL};
    err = ma_ha_link_start(&link_cbs);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "link: %s", esp_err_to_name(err));
        if (first_err == ESP_OK) {
            first_err = err;
        }
    }
    err = bind_button();
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "button: %s", esp_err_to_name(err));
        if (first_err == ESP_OK) {
            first_err = err;
        }
    }
    /* VOX-02 (D-21 leg b): the privacy counters once at 300 s after boot, then at every turn end. */
    int64_t boot_us = esp_timer_get_time();
    if (boot_us < PRIVACY_WINDOW_US) {
        (void)esp_timer_start_once(s_priv_timer, PRIVACY_WINDOW_US - boot_us);
    } else {
        priv_timer_cb(NULL);
    }
    ma_mem_mark("voice.post");
    return first_err;
}
