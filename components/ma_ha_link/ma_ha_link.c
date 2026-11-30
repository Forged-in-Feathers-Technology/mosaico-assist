/*
 * The persistent Home Assistant session, device glue (HA-01). The decisions live in the pure core
 * (ma_ha_link_core.c); this file owns the one link task, the queue of inputs, one
 * esp_websocket_client per session, the Wi-Fi and settings callbacks and the consumer API.
 *
 * Policy: logs carry codes, sizes and fixed names only. Never the token, a URL, a host, a path, a
 * pipeline id or any text Home Assistant sent. The token is read into a stack buffer for the auth
 * send only and scrubbed straight after. Every long-lived allocation is made once at start and
 * lives in PSRAM when it can, so the 31 KB internal block is not eroded (Research Pitfall 6).
 *
 * Threads: the WebSocket task only queues (never blocks, never takes the lock); the link task
 * runs the core and the consumer callbacks; consumer send_* calls run on the caller's task. All
 * core access and every send happen under one recursive lock, so a callback may call send_*.
 */
#include "ma_ha_link.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "esp_crt_bundle.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "esp_websocket_client.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "ma_ha_cfg.h"
#include "ma_ha_link_core.h"
#include "ma_ha_proto.h"
#include "ma_memprobe.h"
#include "wifi_manager.h"

static const char *TAG = "ma_ha_link";

#define LINK_TASK_STACK   8192
#define LINK_TASK_PRIO    5
#define LINK_QUEUE_LEN    24
#define TICK_MS           250
#define RX_SLOTS          4                      /* complete messages waiting for the link task */
#define WS_TASK_STACK     6144
#define WS_BUFFER         4096
#define WS_CONNECT_MS     10000
#define WS_PING_SEC       15                     /* dead link within about 45 s */
#define WS_PONG_TIMEOUT   40
#define WS_OP_TEXT        0x1
#define TX_CAP            8192                   /* one outgoing JSON text */
#define AUDIO_SAMPLES_MAX 4096                   /* one audio frame: 256 ms at 16 kHz */
#define AUDIO_FRAME_CAP   (1 + 2 * AUDIO_SAMPLES_MAX)
#define SEND_TIMEOUT_MS   2000
#define PAUSE_WAIT_MS     3000
#define AUTH_MSG_CAP      512
#define WS_URL_CAP        (MA_HA_BASE_URL_MAX + 40)

typedef enum {
    Q_WIFI,        /* Wi-Fi state changed: read s_wifi_up */
    Q_CFG,         /* settings (may have) changed: read ma_ha_cfg */
    Q_WS_OPEN,
    Q_WS_CLOSED,
    Q_TEXT,        /* slot, len */
    Q_PAUSE,
    Q_RESUME,
} q_kind_t;

typedef struct {
    uint8_t kind;
    uint8_t slot;
    uint32_t gen;
    size_t len;
} q_item_t;

typedef struct {
    uint32_t gen;
    esp_websocket_client_handle_t ws;
    int asm_slot;          /* slot being filled by the WebSocket task, -1 when none */
    bool asm_bad;          /* the message in progress is dropped */
    bool closed_posted;    /* Q_WS_CLOSED was queued: once per session */
    unsigned connects;     /* BEFORE_CONNECT events seen: more than one is a followed redirect */
    bool redirected;       /* the client followed a 3xx upgrade answer: nothing more is passed on */
} session_t;

static ma_ha_link_core_t *s_core;
static SemaphoreHandle_t s_lock;               /* recursive */
static QueueHandle_t s_q;
static SemaphoreHandle_t s_pause_done;         /* binary: the link task closed the session for a pause */
static ma_ha_link_cbs_t s_cbs;
static volatile bool s_wifi_up;
static volatile bool s_started;
static char *s_rx[RX_SLOTS];
static volatile bool s_rx_busy[RX_SLOTS];
static portMUX_TYPE s_rx_mux = portMUX_INITIALIZER_UNLOCKED;
static char *s_tx;
static uint8_t *s_frame;
static session_t *s_sess;                      /* link task and, under the lock, send_* */
static uint32_t s_gen;
static bool s_tls_marked;                      /* tls.pre / tls.post done for the first wss connect */
static bool s_tls_pending;
static unsigned s_rx_dropped;

static uint32_t now_ms(void)
{
    return (uint32_t)(esp_timer_get_time() / 1000);
}

static void *alloc_big(size_t n)
{
    void *p = heap_caps_calloc(1, n, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    return p != NULL ? p : calloc(1, n);
}

/* A write the compiler may not drop: scrubs a secret buffer. */
static void scrub(void *p, size_t n)
{
    volatile unsigned char *v = (volatile unsigned char *)p;
    while (n-- > 0) {
        *v++ = 0;
    }
}

static const char *status_name(ma_ha_link_status_t s)
{
    switch (s) {
    case MA_LINK_UNCONFIGURED: return "unconfigured";
    case MA_LINK_WIFI_DOWN: return "wifi_down";
    case MA_LINK_CONNECTING: return "connecting";
    case MA_LINK_UP: return "up";
    case MA_LINK_HA_DOWN: return "ha_down";
    case MA_LINK_AUTH_FAILED: return "auth_failed";
    }
    return "?";
}

/* ---- rx slots: complete messages from the WebSocket task to the link task -------------- */

static int rx_acquire(void)
{
    int got = -1;
    portENTER_CRITICAL(&s_rx_mux);
    for (int i = 0; i < RX_SLOTS; i++) {
        if (!s_rx_busy[i]) {
            s_rx_busy[i] = true;
            got = i;
            break;
        }
    }
    portEXIT_CRITICAL(&s_rx_mux);
    return got;
}

static void rx_release(int slot)
{
    if (slot >= 0 && slot < RX_SLOTS) {
        s_rx_busy[slot] = false;
    }
}

static bool post(q_kind_t kind, uint32_t gen, int slot, size_t len)
{
    if (s_q == NULL) {
        return false;
    }
    q_item_t it = {.kind = (uint8_t)kind, .slot = (uint8_t)(slot < 0 ? 0 : slot), .gen = gen, .len = len};
    return xQueueSend(s_q, &it, 0) == pdTRUE;
}

/* ---- WebSocket events (on the WebSocket task: queue only) ------------------------------- */

static void ws_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    (void)base;
    session_t *s = (session_t *)arg;
    esp_websocket_event_data_t *d = (esp_websocket_event_data_t *)data;
    switch (id) {
    case WEBSOCKET_EVENT_BEFORE_CONNECT:
        /* WR-02: esp_websocket_client 1.8.0 follows a 3xx upgrade answer to any host (it has no
         * same-host option; CONFIG_ESP_WS_CLIENT_REDIRECT_SAME_HOST_ONLY does not exist in it)
         * and dispatches BEFORE_CONNECT once more. With auto reconnect off, a second
         * BEFORE_CONNECT in one session can only be a redirect. The session ends here as a
         * closed transport, before auth_required can make the link send the token. */
        if (++s->connects > 1) {
            s->redirected = true;
            if (!s->closed_posted) {
                s->closed_posted = true;
                (void)post(Q_WS_CLOSED, s->gen, 0, 0);
            }
        }
        break;
    case WEBSOCKET_EVENT_CONNECTED:
        if (!s->redirected) {
            (void)post(Q_WS_OPEN, s->gen, 0, 0);
        }
        break;
    case WEBSOCKET_EVENT_DATA:
        if (s->redirected) {
            break;
        }
        if (d == NULL || d->op_code != WS_OP_TEXT || d->data_len < 0 || d->payload_len < 0 ||
            d->payload_offset < 0) {
            break;   /* binary and control frames carry nothing the core needs */
        }
        if (d->payload_offset == 0) {
            /* WR-06: a new message begins while the last one never completed (a lost
             * continuation chunk): its slot would stay busy for good. Give it back first. */
            if (s->asm_slot >= 0) {
                rx_release(s->asm_slot);
            }
            s->asm_slot = -1;
            s->asm_bad = false;
            if (d->payload_len == 0 || d->payload_len > MA_HA_JSON_MAX) {
                s->asm_bad = true;   /* over the cap: dropped and counted */
                s_rx_dropped++;
            } else {
                s->asm_slot = rx_acquire();
                if (s->asm_slot < 0) {
                    s->asm_bad = true;   /* no free slot */
                    s_rx_dropped++;
                }
            }
        }
        if (s->asm_bad || s->asm_slot < 0) {
            break;
        }
        {
            size_t off = (size_t)d->payload_offset;
            size_t n = (size_t)d->data_len;
            if (off + n > MA_HA_JSON_MAX) {
                s->asm_bad = true;
                s_rx_dropped++;
                rx_release(s->asm_slot);
                s->asm_slot = -1;
                break;
            }
            memcpy(s_rx[s->asm_slot] + off, d->data_ptr, n);
            if (off + n >= (size_t)d->payload_len) {
                int slot = s->asm_slot;
                s->asm_slot = -1;
                if (!post(Q_TEXT, s->gen, slot, (size_t)d->payload_len)) {
                    rx_release(slot);
                    s_rx_dropped++;
                }
            }
        }
        break;
    case WEBSOCKET_EVENT_ERROR:
    case WEBSOCKET_EVENT_DISCONNECTED:
    case WEBSOCKET_EVENT_CLOSED:
        if (!s->closed_posted) {   /* ERROR then DISCONNECTED is one drop, queued once */
            s->closed_posted = true;
            (void)post(Q_WS_CLOSED, s->gen, 0, 0);
        }
        break;
    default:
        break;
    }
}

/* ---- session ---------------------------------------------------------------------------- */

static void release_session(void)
{
    session_t *s = s_sess;
    if (s == NULL) {
        return;
    }
    s_sess = NULL;
    if (s->ws != NULL) {
        (void)esp_websocket_client_stop(s->ws);
        (void)esp_websocket_client_destroy(s->ws);
    }
    rx_release(s->asm_slot);
    free(s);
}

/* Open one session toward the configured base URL. False when it could not even start. */
static bool open_session(void)
{
    release_session();
    ma_ha_cfg_view_t v;
    ma_ha_url_t parts;
    char ws_url[WS_URL_CAP];
    if (ma_ha_cfg_get(&v) != ESP_OK || !ma_ha_url_validate(ma_ha_cfg_active_url(&v), &parts) ||
        ma_ha_ws_url(&parts, ws_url, sizeof(ws_url)) < 0) {
        return false;
    }
    session_t *s = calloc(1, sizeof(*s));
    if (s == NULL) {
        return false;
    }
    s->gen = ++s_gen;
    s->asm_slot = -1;
    esp_websocket_client_config_t wc = {
        .uri = ws_url,
        .disable_auto_reconnect = true,   /* the link owns the backoff (Research Pitfall 4) */
        .task_stack = WS_TASK_STACK,
        .buffer_size = WS_BUFFER,
        .network_timeout_ms = WS_CONNECT_MS,
        .ping_interval_sec = WS_PING_SEC,
        .pingpong_timeout_sec = WS_PONG_TIMEOUT,
        .keep_alive_enable = true,
        .crt_bundle_attach = parts.tls ? esp_crt_bundle_attach : NULL,
    };
    bool mark = parts.tls && !s_tls_marked;
    if (mark) {
        ma_mem_mark("tls.pre");
        s_tls_pending = true;
    }
    s->ws = esp_websocket_client_init(&wc);
    scrub(ws_url, sizeof(ws_url));
    if (s->ws == NULL || esp_websocket_register_events(s->ws, WEBSOCKET_EVENT_ANY, ws_event, s) != ESP_OK) {
        if (s->ws != NULL) {
            (void)esp_websocket_client_destroy(s->ws);
        }
        free(s);
        return false;
    }
    s_sess = s;
    if (esp_websocket_client_start(s->ws) != ESP_OK) {
        release_session();
        return false;
    }
    return true;
}

/* The first wss connect has an answer (opened or failed): close the tls.pre / tls.post bracket. */
static void tls_post_once(void)
{
    if (s_tls_pending) {
        s_tls_pending = false;
        s_tls_marked = true;
        ma_mem_mark("tls.post");
    }
}

/* The token is stored but cannot be sent: it is held like a rejected token, with a log line,
 * not retried (WR-05). Set by send_core_text, consumed by feed(). */
static bool s_auth_unusable;

/* Build and send one of the core's own texts. */
static bool send_core_text(const ma_ha_link_out_t *o)
{
    if (s_sess == NULL || s_sess->ws == NULL || s_sess->redirected) {
        return false;   /* WR-02: nothing is sent to a host the client was redirected to */
    }
    char msg[AUTH_MSG_CAP];
    int n = -1;
    if (o->send_kind == MA_LINK_SEND_AUTH) {
        char token[MA_HA_CFG_TOKEN_CAP];
        if (ma_ha_cfg_copy_token(token, sizeof(token)) == ESP_OK) {
            n = ma_ha_build_auth(msg, sizeof(msg), token);
            if (n <= 0) {
                /* The auth message does not fit AUTH_MSG_CAP (escapable characters). A retry
                 * would fail the same way forever, so end the session as an auth failure. */
                ESP_LOGE(TAG, "auth message does not fit: token unusable");
                s_auth_unusable = true;
                scrub(token, sizeof(token));
                scrub(msg, sizeof(msg));
                return true;   /* not a transport failure: feed() holds the link */
            }
        }
        scrub(token, sizeof(token));
    } else {
        /* After auth_ok the core asks for the pipelines; once UP it asks for the conversation
         * agents (D-09), so the cache fills at every link-up. */
        if (o->send_kind != MA_LINK_SEND_AGENT_LIST && o->send_kind != MA_LINK_SEND_PIPELINE_LIST) {
            return true;   /* entity, template and occupancy sends: routed in plan 04-15 */
        }
        const ma_ha_link_cmd_t kind = o->send_kind == MA_LINK_SEND_AGENT_LIST ? MA_LINK_CMD_AGENT_LIST
                                                                              : MA_LINK_CMD_PIPELINE_LIST;
        n = ma_ha_link_core_build(s_core, kind, o->id, NULL, 0, msg, sizeof(msg));
    }
    int sent = -1;
    if (n > 0) {
        sent = esp_websocket_client_send_text(s_sess->ws, msg, n, pdMS_TO_TICKS(SEND_TIMEOUT_MS));
    }
    scrub(msg, sizeof(msg));
    return sent > 0;
}

/* Run the core's outputs. Returns true when the transport could not be opened or a send failed:
 * the caller then reports the transport as closed. */
static bool execute(const ma_ha_link_outs_t *outs)
{
    bool failed = false;
    for (size_t i = 0; i < outs->n; i++) {
        const ma_ha_link_out_t *o = &outs->o[i];
        switch (o->act) {
        case MA_LINK_OUT_OPEN_TRANSPORT:
            if (!open_session()) {
                ESP_LOGW(TAG, "open failed");
                failed = true;
            }
            break;
        case MA_LINK_OUT_CLOSE_TRANSPORT:
            release_session();
            break;
        case MA_LINK_OUT_SEND_TEXT:
            if (!send_core_text(o)) {
                ESP_LOGW(TAG, "send failed");
                failed = true;
            }
            break;
        case MA_LINK_OUT_STATUS:
            ESP_LOGI(TAG, "status %s", status_name(o->status));
            if (s_cbs.on_status != NULL) {
                s_cbs.on_status(o->status, s_cbs.ctx);
            }
            break;
        case MA_LINK_OUT_DELIVER:
            if (s_cbs.on_message != NULL) {
                s_cbs.on_message(o->msg, o->json, o->len, s_cbs.ctx);
            }
            break;
        default:
            break;   /* MA_LINK_OUT_ENTITY and MA_LINK_OUT_SATELLITE: routed in plan 04-15 */
        }
    }
    return failed;
}

/* Feed one input to the core and run what it asks. A failed open or send is fed back as a
 * closed transport (a few times at most: the core schedules the retry). */
static void feed(const ma_ha_link_in_t *first)
{
    static const char k_auth_invalid[] = "{\"type\":\"auth_invalid\"}";
    ma_ha_link_in_t in = *first;
    for (int guard = 0; guard < 4; guard++) {
        ma_ha_link_outs_t outs;
        ma_ha_link_core_step(s_core, &in, &outs);
        const bool failed = execute(&outs);
        memset(&in, 0, sizeof(in));
        in.now_ms = now_ms();
        if (s_auth_unusable) {
            /* WR-05: the core's own auth_invalid path: status AUTH_FAILED, held until the
             * settings change, no backoff retry. */
            s_auth_unusable = false;
            in.kind = MA_LINK_IN_TEXT;
            in.text = k_auth_invalid;
            in.len = sizeof(k_auth_invalid) - 1;
        } else if (failed) {
            in.kind = MA_LINK_IN_TRANSPORT_CLOSED;
        } else {
            return;
        }
    }
}

static void feed_simple(ma_ha_link_in_kind_t kind, bool flag)
{
    ma_ha_link_in_t in;
    memset(&in, 0, sizeof(in));
    in.kind = kind;
    in.flag = flag;
    in.now_ms = now_ms();
    feed(&in);
}

static void feed_settings(void)
{
    ma_ha_cfg_view_t v;
    ma_ha_url_t parts;
    ma_ha_link_in_t in;
    memset(&in, 0, sizeof(in));
    in.kind = MA_LINK_IN_CONFIGURED;
    in.now_ms = now_ms();
    in.text = "";
    if (ma_ha_cfg_get(&v) == ESP_OK) {
        const char *url = ma_ha_cfg_active_url(&v);
        in.flag = url[0] != '\0' && ma_ha_url_validate(url, &parts) && v.token_set;
        in.text = v.pipeline;
    }
    feed(&in);
}

static void handle(const q_item_t *it)
{
    bool current = s_sess != NULL && s_sess->gen == it->gen;
    switch ((q_kind_t)it->kind) {
    case Q_WIFI:
        feed_simple(MA_LINK_IN_WIFI, s_wifi_up);
        break;
    case Q_CFG:
        feed_settings();
        break;
    case Q_WS_OPEN:
        if (current) {
            tls_post_once();
            feed_simple(MA_LINK_IN_TRANSPORT_OPEN, false);
        }
        break;
    case Q_WS_CLOSED:
        if (current) {
            tls_post_once();
            feed_simple(MA_LINK_IN_TRANSPORT_CLOSED, false);
        }
        break;
    case Q_TEXT:
        if (current) {
            ma_ha_link_in_t in;
            memset(&in, 0, sizeof(in));
            in.kind = MA_LINK_IN_TEXT;
            in.now_ms = now_ms();
            in.text = s_rx[it->slot];
            in.len = it->len;
            feed(&in);
        }
        rx_release(it->slot);
        break;
    case Q_PAUSE:
        feed_simple(MA_LINK_IN_PAUSE, false);
        xSemaphoreGive(s_pause_done);
        break;
    case Q_RESUME:
        feed_simple(MA_LINK_IN_RESUME, false);
        break;
    }
}

static void link_task(void *arg)
{
    (void)arg;
    for (;;) {
        q_item_t it;
        bool got = xQueueReceive(s_q, &it, pdMS_TO_TICKS(TICK_MS)) == pdTRUE;
        xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
        if (got) {
            handle(&it);
        } else {
            feed_simple(MA_LINK_IN_TICK, false);
        }
        xSemaphoreGiveRecursive(s_lock);
    }
}

/* ---- callbacks from other components -------------------------------------------------------- */

static void wifi_cb(const wifi_manager_event_t *e, void *ctx)
{
    (void)ctx;
    if (e != NULL) {
        s_wifi_up = e->sta_connected;
        (void)post(Q_WIFI, 0, 0, 0);
    }
}

static void cfg_cb(void *ctx)
{
    (void)ctx;
    (void)post(Q_CFG, 0, 0, 0);
}

/* ---- public API ------------------------------------------------------------------------- */

esp_err_t ma_ha_link_start(const ma_ha_link_cbs_t *cbs)
{
    if (s_started) {
        return ESP_ERR_INVALID_STATE;
    }
    ma_mem_mark("ha.pre");
    if (cbs != NULL) {
        s_cbs = *cbs;
    }
    s_core = alloc_big(sizeof(*s_core));
    s_tx = alloc_big(TX_CAP);
    s_frame = alloc_big(AUDIO_FRAME_CAP);
    for (int i = 0; i < RX_SLOTS; i++) {
        s_rx[i] = alloc_big((size_t)MA_HA_JSON_MAX + 1);
    }
    s_lock = xSemaphoreCreateRecursiveMutex();
    s_q = xQueueCreate(LINK_QUEUE_LEN, sizeof(q_item_t));
    s_pause_done = xSemaphoreCreateBinary();
    bool ok = s_core != NULL && s_tx != NULL && s_frame != NULL && s_lock != NULL && s_q != NULL &&
              s_pause_done != NULL;
    for (int i = 0; ok && i < RX_SLOTS; i++) {
        ok = s_rx[i] != NULL;
    }
    if (!ok) {
        ESP_LOGE(TAG, "start: out of memory");
        return ESP_ERR_NO_MEM;
    }
    ma_ha_link_core_init(s_core, esp_random(), now_ms());

    BaseType_t created;
#if CONFIG_FREERTOS_TASK_CREATE_ALLOW_EXT_MEM
    created = xTaskCreatePinnedToCoreWithCaps(link_task, "ha_link", LINK_TASK_STACK, NULL, LINK_TASK_PRIO,
                                              NULL, tskNO_AFFINITY, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (created != pdPASS) {
        created = xTaskCreatePinnedToCoreWithCaps(link_task, "ha_link", LINK_TASK_STACK, NULL,
                                                  LINK_TASK_PRIO, NULL, tskNO_AFFINITY,
                                                  MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    }
#else
    created = xTaskCreate(link_task, "ha_link", LINK_TASK_STACK, NULL, LINK_TASK_PRIO, NULL);
#endif
    if (created != pdPASS) {
        ESP_LOGE(TAG, "start: no task");
        return ESP_ERR_NO_MEM;
    }
    s_started = true;
    ma_ha_cfg_set_change_cb(cfg_cb, NULL);
    (void)post(Q_CFG, 0, 0, 0);   /* the settings as they are now */
    /* Registering publishes the current Wi-Fi snapshot to this listener at once. */
    esp_err_t err = wifi_manager_register_event_callback(wifi_cb, NULL);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "wifi listener not registered: %s", esp_err_to_name(err));
    }
    ma_mem_mark("ha.post");
    return ESP_OK;
}

ma_ha_link_status_t ma_ha_link_status(void)
{
    ma_ha_link_status_t st = MA_LINK_UNCONFIGURED;
    if (s_started) {
        xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
        st = s_core->status_set ? s_core->status : MA_LINK_UNCONFIGURED;
        xSemaphoreGiveRecursive(s_lock);
    }
    return st;
}

esp_err_t ma_ha_link_pause(void)
{
    if (!s_started) {
        return ESP_OK;
    }
    (void)xSemaphoreTake(s_pause_done, 0);   /* forget an old, unclaimed give */
    q_item_t it = {.kind = Q_PAUSE};
    if (xQueueSend(s_q, &it, pdMS_TO_TICKS(500)) != pdTRUE) {
        return ESP_ERR_TIMEOUT;
    }
    return xSemaphoreTake(s_pause_done, pdMS_TO_TICKS(PAUSE_WAIT_MS)) == pdTRUE ? ESP_OK : ESP_ERR_TIMEOUT;
}

void ma_ha_link_resume(void)
{
    if (!s_started) {
        return;
    }
    q_item_t it = {.kind = Q_RESUME};
    (void)xQueueSend(s_q, &it, pdMS_TO_TICKS(500));
}

/* Reserve an id, build the text with the resolved pipeline, send it. agent_id and conv_id are
 * used by MA_LINK_CMD_CONVERSATION_TO only. */
static esp_err_t send_cmd(ma_ha_link_cmd_t kind, const char *text, uint32_t arg, const char *agent_id,
                          const char *conv_id, uint32_t *out_id)
{
    if (!s_started) {
        return ESP_ERR_INVALID_STATE;
    }
    if ((kind == MA_LINK_CMD_CONVERSATION || kind == MA_LINK_CMD_RUN_TTS ||
         kind == MA_LINK_CMD_CONVERSATION_TO) && text == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    if (kind == MA_LINK_CMD_CONVERSATION_TO &&
        (text[0] == '\0' || agent_id == NULL || agent_id[0] == '\0')) {
        return ESP_ERR_INVALID_ARG;
    }
    esp_err_t rc = ESP_ERR_INVALID_STATE;
    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    if (ma_ha_link_core_ready(s_core) && s_sess != NULL && s_sess->ws != NULL) {
        uint32_t id = ma_ha_link_core_cmd_begin(s_core, kind, arg);
        if (id == 0) {
            rc = ESP_ERR_NO_MEM;   /* the table of commands in flight is full */
        } else {
            int n = kind == MA_LINK_CMD_CONVERSATION_TO
                        ? ma_ha_link_core_build_conversation_to(s_core, id, text, agent_id, conv_id, s_tx, TX_CAP)
                        : ma_ha_link_core_build(s_core, kind, id, text, arg, s_tx, TX_CAP);
            if (n <= 0) {
                ma_ha_link_core_cmd_abort(s_core, id);
                rc = ESP_ERR_INVALID_SIZE;
            } else if (esp_websocket_client_send_text(s_sess->ws, s_tx, n,
                                                      pdMS_TO_TICKS(SEND_TIMEOUT_MS)) <= 0) {
                ma_ha_link_core_cmd_abort(s_core, id);
                rc = ESP_FAIL;
            } else {
                if (out_id != NULL) {
                    *out_id = id;
                }
                rc = ESP_OK;
            }
        }
    }
    xSemaphoreGiveRecursive(s_lock);
    return rc;
}

esp_err_t ma_ha_link_send_run_stt(uint32_t *out_id)
{
    return send_cmd(MA_LINK_CMD_RUN_STT, NULL, 0, NULL, NULL, out_id);
}

esp_err_t ma_ha_link_send_conversation(const char *text, uint32_t *out_id)
{
    return send_cmd(MA_LINK_CMD_CONVERSATION, text, 0, NULL, NULL, out_id);
}

esp_err_t ma_ha_link_send_conversation_to(const char *text, const char *agent_id,
                                          const char *conversation_id_or_null, uint32_t *out_id)
{
    return send_cmd(MA_LINK_CMD_CONVERSATION_TO, text, 0, agent_id, conversation_id_or_null, out_id);
}

static esp_err_t copy_agent(const char *(*pick)(const ma_ha_link_core_t *), char *out, size_t cap)
{
    if (out == NULL || cap == 0) {
        return ESP_ERR_INVALID_ARG;
    }
    out[0] = '\0';
    if (!s_started) {
        return ESP_ERR_NOT_FOUND;
    }
    esp_err_t rc = ESP_ERR_NOT_FOUND;
    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    const char *id = pick(s_core);
    if (id != NULL && id[0] != '\0') {
        const size_t len = strlen(id);
        if (len >= cap) {
            rc = ESP_ERR_INVALID_SIZE;
        } else {
            memcpy(out, id, len + 1);
            rc = ESP_OK;
        }
    }
    xSemaphoreGiveRecursive(s_lock);
    return rc;
}

esp_err_t ma_ha_link_auto_agent(char *out, size_t cap)
{
    return copy_agent(ma_ha_link_core_auto_agent, out, cap);
}

esp_err_t ma_ha_link_first_agent(char *out, size_t cap)
{
    return copy_agent(ma_ha_link_core_first_agent, out, cap);
}

esp_err_t ma_ha_link_send_run_tts(const char *text, uint32_t *out_id)
{
    return send_cmd(MA_LINK_CMD_RUN_TTS, text, 0, NULL, NULL, out_id);
}

esp_err_t ma_ha_link_send_unsubscribe(uint32_t subscription_id)
{
    return send_cmd(MA_LINK_CMD_UNSUBSCRIBE, NULL, subscription_id, NULL, NULL, NULL);
}

static esp_err_t send_frame(size_t n)
{
    esp_err_t rc = ESP_FAIL;
    if (esp_websocket_client_send_bin(s_sess->ws, (const char *)s_frame, (int)n,
                                      pdMS_TO_TICKS(SEND_TIMEOUT_MS)) > 0) {
        rc = ESP_OK;
    }
    return rc;
}

esp_err_t ma_ha_link_send_audio(uint8_t handler, const int16_t *pcm, size_t samples)
{
    if (!s_started) {
        return ESP_ERR_INVALID_STATE;
    }
    if (pcm == NULL || samples == 0 || samples > AUDIO_SAMPLES_MAX) {
        return ESP_ERR_INVALID_ARG;
    }
    esp_err_t rc = ESP_ERR_INVALID_STATE;
    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    if (ma_ha_link_core_ready(s_core) && s_sess != NULL && s_sess->ws != NULL) {
        size_t n = ma_ha_pcm_frame(s_frame, AUDIO_FRAME_CAP, handler, pcm, samples);
        rc = n > 0 ? send_frame(n) : ESP_ERR_INVALID_SIZE;
    }
    xSemaphoreGiveRecursive(s_lock);
    return rc;
}

esp_err_t ma_ha_link_send_end(uint8_t handler)
{
    if (!s_started) {
        return ESP_ERR_INVALID_STATE;
    }
    esp_err_t rc = ESP_ERR_INVALID_STATE;
    xSemaphoreTakeRecursive(s_lock, portMAX_DELAY);
    if (ma_ha_link_core_ready(s_core) && s_sess != NULL && s_sess->ws != NULL) {
        size_t n = ma_ha_end_frame(s_frame, AUDIO_FRAME_CAP, handler);
        rc = n > 0 ? send_frame(n) : ESP_ERR_INVALID_SIZE;
    }
    xSemaphoreGiveRecursive(s_lock);
    return rc;
}

bool ma_ha_link_get_base_url(char *out, size_t cap)
{
    ma_ha_cfg_view_t v;
    if (out == NULL || cap == 0) {
        return false;
    }
    out[0] = '\0';
    const char *url = NULL;
    if (ma_ha_cfg_get(&v) == ESP_OK) {
        url = ma_ha_cfg_active_url(&v);
    }
    if (url == NULL || url[0] == '\0' || strlen(url) >= cap) {
        return false;
    }
    memcpy(out, url, strlen(url) + 1);
    return true;
}
