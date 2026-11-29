/*
 * Test connection, device glue (CFG-02, CFG-03). The step machine in ma_ha_test_core.c decides;
 * this file owns the task, the REST pre-flight (esp_http_client, no redirects), the WebSocket
 * session (esp_websocket_client) and the single result slot.
 *
 * Policy: logs carry codes, sizes and fixed cause names only. Never the token, a URL, a host, a
 * path, a pipeline id or any text Home Assistant sent. The token lives in one heap buffer for the
 * run and is scrubbed afterwards. A test never writes NVS.
 */
#include "ma_ha_link.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "esp_crt_bundle.h"
#include "esp_heap_caps.h"
#include "esp_http_client.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_tls_errors.h"
#include "esp_websocket_client.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "ma_ha_cfg.h"
#include "ma_ha_proto.h"
#include "ma_memprobe.h"
#include "mbedtls/bignum.h"
#include "mbedtls/pk.h"
#include "mbedtls/ssl.h"
#include "mbedtls/x509.h"
#include "psa/crypto.h"

static const char *TAG = "ma_ha_test";

#define TASK_STACK        12288   /* TLS handshake plus cJSON: PSRAM stack when allowed */
#define TASK_PRIO         4
#define WS_TASK_STACK     6144
#define WS_BUFFER         4096
#define BODY_KEEP         256     /* pre-flight body bytes kept (the API root answer is 28) */
#define AUTH_MSG_CAP      512
#define SMALL_MSG_CAP     160
#define WS_URL_CAP        (MA_HA_BASE_URL_MAX + 40)
#define API_URL_CAP       (MA_HA_BASE_URL_MAX + 40)
#define WS_OP_TEXT        0x1

#define EV_RX    (1u << 0)   /* one complete text message waits in rx */
#define EV_ERR   (1u << 1)   /* an error event; err holds its codes */
#define EV_DISC  (1u << 2)   /* the WebSocket closed or disconnected */
#define EV_CONN  (1u << 3)   /* the WebSocket connected (TCP, TLS and upgrade done) */

/* The integers ma_ha_proto mirrors so that it includes no IDF header must equal the symbols they
 * mirror in the pinned tree. A mismatch fails the build here (Research Pitfall 5; the values were
 * first copied from a different IDF checkout than the pinned one). */
_Static_assert(MA_HA_ESP_ERR_ESP_TLS_BASE == ESP_ERR_ESP_TLS_BASE, "esp-tls base");
_Static_assert(MA_HA_ESP_ERR_TLS_CANNOT_RESOLVE_HOSTNAME == ESP_ERR_ESP_TLS_CANNOT_RESOLVE_HOSTNAME,
               "cannot resolve hostname");
_Static_assert(MA_HA_ESP_ERR_TLS_CANNOT_CREATE_SOCKET == ESP_ERR_ESP_TLS_CANNOT_CREATE_SOCKET,
               "cannot create socket");
_Static_assert(MA_HA_ESP_ERR_TLS_FAILED_CONNECT_TO_HOST == ESP_ERR_ESP_TLS_FAILED_CONNECT_TO_HOST,
               "failed connect to host");
_Static_assert(MA_HA_ESP_ERR_TLS_SOCKET_SETOPT_FAILED == ESP_ERR_ESP_TLS_SOCKET_SETOPT_FAILED,
               "setopt failed");
_Static_assert(MA_HA_ESP_ERR_TLS_CONNECTION_TIMEOUT == ESP_ERR_ESP_TLS_CONNECTION_TIMEOUT,
               "connection timeout");
_Static_assert(MA_HA_ESP_ERR_TLS_TCP_CLOSED_FIN == ESP_ERR_ESP_TLS_TCP_CLOSED_FIN, "tcp closed fin");
_Static_assert(MA_HA_ESP_ERR_TLS_SERVER_HANDSHAKE_TIMEOUT == ESP_ERR_ESP_TLS_SERVER_HANDSHAKE_TIMEOUT,
               "handshake timeout");
_Static_assert(MA_HA_ESP_ERR_MBEDTLS_FIRST == ESP_ERR_MBEDTLS_CERT_PARTLY_OK, "first mbedtls code");
_Static_assert(MA_HA_ESP_ERR_MBEDTLS_LAST == ESP_ERR_MBEDTLS_SSL_READ_FAILED, "last mbedtls code");
_Static_assert(MA_HA_ESP_ERR_NO_MEM == ESP_ERR_NO_MEM, "esp no mem");
_Static_assert(MA_HA_MBEDTLS_ERR_X509_CERT_VERIFY_FAILED == MBEDTLS_ERR_X509_CERT_VERIFY_FAILED,
               "x509 verify failed");
_Static_assert(MA_HA_MBEDTLS_X509_BADCERT_NOT_TRUSTED == MBEDTLS_X509_BADCERT_NOT_TRUSTED,
               "badcert not trusted");
_Static_assert(MA_HA_PSA_ERROR_INSUFFICIENT_MEMORY == PSA_ERROR_INSUFFICIENT_MEMORY, "psa no mem");
_Static_assert(MA_HA_PSA_ERROR_INSUFFICIENT_MEMORY == MBEDTLS_ERR_SSL_ALLOC_FAILED, "ssl alloc");
_Static_assert(MA_HA_PSA_ERROR_INSUFFICIENT_MEMORY == MBEDTLS_ERR_X509_ALLOC_FAILED, "x509 alloc");
_Static_assert(MA_HA_PSA_ERROR_INSUFFICIENT_MEMORY == MBEDTLS_ERR_PK_ALLOC_FAILED, "pk alloc");
_Static_assert(MA_HA_PSA_ERROR_INSUFFICIENT_MEMORY == MBEDTLS_ERR_MPI_ALLOC_FAILED, "mpi alloc");

typedef struct {
    char url[MA_HA_CFG_URL_CAP];
    char token[MA_HA_CFG_TOKEN_CAP];
    ma_ha_url_t parts;
    ma_ha_test_t t;                      /* step machine and result, about 8 KB */
    esp_websocket_client_handle_t ws;
    EventGroupHandle_t ev;
    char *rx;                            /* MA_HA_JSON_MAX bytes, handler-written */
    size_t rx_len;
    bool rx_collide;                     /* a message began while the task still held the last */
    bool rx_bad;                         /* the current message is over MA_HA_JSON_MAX */
    ma_ha_cause_in_t err;                /* codes of the last error event */
    bool ws_marked;                      /* tls.ws.post was recorded */
    unsigned connects;                   /* BEFORE_CONNECT events seen: more than one is a redirect */
    volatile bool redirected;            /* the client followed a 3xx upgrade answer (WR-02) */
    char body[BODY_KEEP];                /* pre-flight body */
    size_t body_len;
} session_t;

static StaticSemaphore_t s_lock_buf;
static SemaphoreHandle_t s_lock;
static portMUX_TYPE s_once = portMUX_INITIALIZER_UNLOCKED;
static bool s_running;
static ma_ha_test_result_t *s_result;    /* allocated once, PSRAM first */

static SemaphoreHandle_t lock_get(void)
{
    if (s_lock == NULL) {
        portENTER_CRITICAL(&s_once);
        if (s_lock == NULL) {
            s_lock = xSemaphoreCreateMutexStatic(&s_lock_buf);
        }
        portEXIT_CRITICAL(&s_once);
    }
    return s_lock;
}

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

/* ---- REST pre-flight ------------------------------------------------------------------- */

static esp_err_t http_event(esp_http_client_event_t *e)
{
    session_t *s = (session_t *)e->user_data;
    if (e->event_id == HTTP_EVENT_ON_DATA && s != NULL && e->data != NULL && e->data_len > 0) {
        size_t room = sizeof(s->body) - s->body_len;
        size_t n = (size_t)e->data_len < room ? (size_t)e->data_len : room;
        memcpy(s->body + s->body_len, e->data, n);
        s->body_len += n;
    }
    return ESP_OK;
}

/* Run GET <base>/api/ with the token. Redirects are never followed: a 3xx comes back as a
 * status and ends the test as `redirect` before any WebSocket exists (T-02-14). Returns true when
 * an HTTP status arrived (*status); false with *ci filled when the transport failed, and
 * *timed_out when the request timed out while connected. */
static bool preflight(session_t *s, uint32_t budget_left_ms, int32_t *status, ma_ha_cause_in_t *ci,
                      bool *timed_out)
{
    char url[API_URL_CAP];
    char bearer[MA_HA_CFG_TOKEN_CAP + 8];
    *timed_out = false;
    if (ma_ha_test_api_url(&s->parts, url, sizeof(url)) < 0) {
        return false;
    }
    int timeout = budget_left_ms > 1000 ? (int)budget_left_ms : 1000;
    esp_http_client_config_t hc = {
        .url = url,
        .method = HTTP_METHOD_GET,
        .timeout_ms = timeout,
        .keep_alive_enable = false,
        .disable_auto_redirect = true, /* never follow a redirect to another host with a token */
        .event_handler = http_event,
        .user_data = s,
        .crt_bundle_attach = esp_crt_bundle_attach,
    };
    esp_http_client_handle_t c = esp_http_client_init(&hc);
    scrub(url, sizeof(url));
    if (c == NULL) {
        return false;
    }
    snprintf(bearer, sizeof(bearer), "Bearer %s", s->token);
    esp_http_client_set_header(c, "Authorization", bearer);
    scrub(bearer, sizeof(bearer));
    esp_http_client_set_header(c, "Accept", "application/json");

    /* D-13: the heap cost of one TLS connect, bracketed (https only; plain http has none). */
    if (s->parts.tls) {
        ma_mem_mark("tls.pre");
    }
    esp_err_t err = esp_http_client_perform(c);
    if (s->parts.tls) {
        ma_mem_mark("tls.post");
    }
    bool got = false;
    if (err == ESP_OK) {
        *status = esp_http_client_get_status_code(c);
        got = true;
    } else {
        int stack_err = 0;
        int flags = 0;
        esp_err_t tls_err = esp_http_client_get_and_clear_last_tls_error(c, &stack_err, &flags);
        memset(ci, 0, sizeof(*ci));
        ci->tls_err = (int32_t)tls_err;
        ci->tls_stack_err = stack_err;
        ci->cert_flags = (uint32_t)flags;
        ci->sock_errno = esp_http_client_get_errno(c);
        *timed_out = (err == ESP_ERR_HTTP_EAGAIN);
        ESP_LOGW(TAG, "preflight failed: %s", esp_err_to_name(err));
    }
    esp_http_client_cleanup(c);
    return got;
}

/* ---- WebSocket session ----------------------------------------------------------------- */

static void ws_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    (void)base;
    session_t *s = (session_t *)arg;
    esp_websocket_event_data_t *d = (esp_websocket_event_data_t *)data;
    switch (id) {
    case WEBSOCKET_EVENT_BEFORE_CONNECT:
        /* WR-02: the pinned client follows a 3xx upgrade answer to any host and raises
         * BEFORE_CONNECT again; auto reconnect is off, so a second one is a redirect. The test
         * ends as cause redirect (a 3xx handshake status) and the token is never sent: no message
         * from the new host reaches the machine. */
        if (++s->connects > 1) {
            s->redirected = true;
            memset(&s->err, 0, sizeof(s->err));
            s->err.http_status = 307;
            xEventGroupSetBits(s->ev, EV_ERR);
        }
        break;
    case WEBSOCKET_EVENT_DATA:
        if (s->redirected) {
            break;
        }
        if (d == NULL || d->op_code != WS_OP_TEXT || d->data_len < 0 || d->payload_len < 0 ||
            d->payload_offset < 0) {
            break;
        }
        if (d->payload_offset == 0) {
            /* Protocol order makes a collision impossible (each answer follows our send); if it
             * ever happens the late message is dropped and the task keeps the earlier one. */
            s->rx_collide = (xEventGroupGetBits(s->ev) & EV_RX) != 0;
            s->rx_bad = !s->rx_collide && d->payload_len > MA_HA_JSON_MAX;
        }
        if (!s->rx_collide && !s->rx_bad) {
            size_t off = (size_t)d->payload_offset;
            size_t n = (size_t)d->data_len;
            if (off + n > MA_HA_JSON_MAX) {
                s->rx_bad = true;
            } else {
                memcpy(s->rx + off, d->data_ptr, n);
            }
        }
        if (!s->rx_collide &&
            (size_t)d->payload_offset + (size_t)d->data_len >= (size_t)d->payload_len) {
            /* Too long to keep: the machine gets a length over the parser limit and ends the test
             * as not_ha without reading the buffer. */
            s->rx_len = s->rx_bad ? (size_t)MA_HA_JSON_MAX + 1 : (size_t)d->payload_len;
            xEventGroupSetBits(s->ev, EV_RX);
        }
        break;
    case WEBSOCKET_EVENT_CONNECTED:
        if (!s->redirected) {
            xEventGroupSetBits(s->ev, EV_CONN);
        }
        break;
    case WEBSOCKET_EVENT_ERROR:
        if (s->redirected) {
            break;   /* keep the redirect result */
        }
        memset(&s->err, 0, sizeof(s->err));
        if (d != NULL) {
            s->err.tls_err = (int32_t)d->error_handle.esp_tls_last_esp_err;
            s->err.tls_stack_err = (int32_t)d->error_handle.esp_tls_stack_err;
            s->err.cert_flags = (uint32_t)d->error_handle.esp_tls_cert_verify_flags;
            s->err.http_status = (int32_t)d->error_handle.esp_ws_handshake_status_code;
            s->err.sock_errno = (int32_t)d->error_handle.esp_transport_sock_errno;
        }
        xEventGroupSetBits(s->ev, EV_ERR);
        break;
    case WEBSOCKET_EVENT_DISCONNECTED:
    case WEBSOCKET_EVENT_CLOSED:
        xEventGroupSetBits(s->ev, EV_DISC);
        break;
    default:
        break;
    }
}

/* Build and send one message. The auth text is scrubbed right after the send. Returns 1 when sent,
 * 0 when the transport failed, -1 when the message could not be built (WR-05: a token whose auth
 * message does not fit; reported as auth_invalid, not as a transport error). */
static int send_kind(session_t *s, const ma_ha_test_output_t *o, uint32_t budget_left_ms)
{
    char msg[AUTH_MSG_CAP];
    int n = -1;
    if (s->redirected) {
        return 0;   /* WR-02: never speak to a host the client was redirected to */
    }
    switch (o->send_kind) {
    case MA_HA_TEST_SEND_AUTH:
        n = ma_ha_build_auth(msg, sizeof(msg), s->token);
        break;
    case MA_HA_TEST_SEND_CURRENT_USER:
        n = ma_ha_build_current_user(msg, SMALL_MSG_CAP, o->send_id);
        break;
    case MA_HA_TEST_SEND_PIPELINE_LIST:
        n = ma_ha_build_pipeline_list(msg, SMALL_MSG_CAP, o->send_id);
        break;
    case MA_HA_TEST_SEND_AGENT_LIST:
        /* D-11: in the language of the preferred pipeline (NULL: Home Assistant's own). */
        n = ma_ha_build_agent_list(msg, SMALL_MSG_CAP, o->send_id, ma_ha_test_agent_language(&s->t));
        break;
    }
    int sent = -1;
    if (n > 0) {
        TickType_t to = pdMS_TO_TICKS(budget_left_ms > 100 ? budget_left_ms : 100);
        sent = esp_websocket_client_send_text(s->ws, msg, n, to);
    }
    scrub(msg, sizeof(msg));
    if (n <= 0) {
        ESP_LOGE(TAG, "message does not fit: not sent");
        return -1;
    }
    return sent > 0 ? 1 : 0;
}

static uint32_t budget_left(const session_t *s)
{
    uint32_t used = now_ms() - s->t.start_ms;
    return used >= MA_HA_TEST_BUDGET_MS ? 0 : MA_HA_TEST_BUDGET_MS - used;
}

/* Feed the machine; true when it finished. */
static bool feed(session_t *s, const ma_ha_test_input_t *in, ma_ha_test_output_t *out)
{
    ma_ha_test_step(&s->t, in, out);
    return out->act == MA_HA_TEST_ACT_DONE;
}

static void run_ws(session_t *s)
{
    char ws_url[WS_URL_CAP];
    ma_ha_test_output_t out;
    ma_ha_test_input_t in;
    memset(&in, 0, sizeof(in));

    if (ma_ha_ws_url(&s->parts, ws_url, sizeof(ws_url)) < 0) {
        in.kind = MA_HA_TEST_IN_TRANSPORT;
        in.now_ms = now_ms();
        (void)feed(s, &in, &out);
        return;
    }
    esp_websocket_client_config_t wc = {
        .uri = ws_url,
        .disable_auto_reconnect = true,
        .task_stack = WS_TASK_STACK,
        .buffer_size = WS_BUFFER,
        .network_timeout_ms = (int)(budget_left(s) > 1000 ? budget_left(s) : 1000),
        .crt_bundle_attach = esp_crt_bundle_attach,
    };
    if (s->parts.tls) {
        ma_mem_mark("tls.ws.pre");
    }
    s->ws = esp_websocket_client_init(&wc);
    scrub(ws_url, sizeof(ws_url));
    if (s->ws == NULL ||
        esp_websocket_register_events(s->ws, WEBSOCKET_EVENT_ANY, ws_event, s) != ESP_OK ||
        esp_websocket_client_start(s->ws) != ESP_OK) {
        in.kind = MA_HA_TEST_IN_TRANSPORT;
        in.now_ms = now_ms();
        (void)feed(s, &in, &out);
        return;
    }
    for (;;) {
        EventBits_t bits = xEventGroupWaitBits(s->ev, EV_RX | EV_ERR | EV_DISC | EV_CONN, pdFALSE,
                                               pdFALSE, pdMS_TO_TICKS(100));
        if (s->parts.tls && !s->ws_marked && (bits & (EV_CONN | EV_ERR | EV_DISC)) != 0) {
            s->ws_marked = true;
            ma_mem_mark("tls.ws.post");   /* the second TLS connect, now with the session open */
        }
        memset(&in, 0, sizeof(in));
        in.now_ms = now_ms();
        if (bits & EV_RX) {
            in.kind = MA_HA_TEST_IN_WS_TEXT;
            in.text = s->rx;
            in.len = s->rx_len;
        } else if (bits & EV_ERR) {
            in.kind = MA_HA_TEST_IN_TRANSPORT;
            in.transport = &s->err;
        } else if (bits & EV_DISC) {
            ma_ha_cause_in_t none;
            memset(&none, 0, sizeof(none));
            in.kind = MA_HA_TEST_IN_TRANSPORT;
            in.transport = &none;
        } else {
            in.kind = MA_HA_TEST_IN_TICK;
        }
        bool done = feed(s, &in, &out);
        if (bits & EV_RX) {
            xEventGroupClearBits(s->ev, EV_RX);   /* the buffer is free for the next message */
        }
        if (done) {
            return;
        }
        const int sr = (out.act == MA_HA_TEST_ACT_SEND) ? send_kind(s, &out, budget_left(s)) : 1;
        if (sr < 0) {
            /* WR-05: the machine reads this as Home Assistant refusing the token. */
            static const char k_auth_invalid[] = "{\"type\":\"auth_invalid\"}";
            memset(&in, 0, sizeof(in));
            in.kind = MA_HA_TEST_IN_WS_TEXT;
            in.now_ms = now_ms();
            in.text = k_auth_invalid;
            in.len = sizeof(k_auth_invalid) - 1;
            if (feed(s, &in, &out)) {
                return;
            }
        } else if (sr == 0) {
            ma_ha_cause_in_t none;
            memset(&none, 0, sizeof(none));
            memset(&in, 0, sizeof(in));
            in.kind = MA_HA_TEST_IN_TRANSPORT;
            in.now_ms = now_ms();
            in.transport = &none;
            if (feed(s, &in, &out)) {
                return;
            }
        }
    }
}

static void run(session_t *s)
{
    ma_ha_test_output_t out;
    ma_ha_test_input_t in;
    memset(&in, 0, sizeof(in));
    ma_ha_test_init(&s->t, now_ms());

    int32_t status = 0;
    ma_ha_cause_in_t ci;
    bool timed_out = false;
    memset(&ci, 0, sizeof(ci));
    bool got = preflight(s, MA_HA_TEST_BUDGET_MS, &status, &ci, &timed_out);
    if (got) {
        in.kind = MA_HA_TEST_IN_PREFLIGHT;
        in.now_ms = now_ms();
        in.status = status;
        in.api_root = ma_ha_test_body_is_api_root(s->body, s->body_len);
    } else if (timed_out) {
        in.kind = MA_HA_TEST_IN_TICK;
        in.now_ms = s->t.start_ms + MA_HA_TEST_BUDGET_MS + 1;   /* connected, but it never answered */
    } else {
        in.kind = MA_HA_TEST_IN_TRANSPORT;
        in.now_ms = now_ms();
        in.transport = &ci;
    }
    if (feed(s, &in, &out) || out.act != MA_HA_TEST_ACT_OPEN_WS) {
        return;
    }
    run_ws(s);
}

static void session_free(session_t *s)
{
    if (s == NULL) {
        return;
    }
    if (s->ws != NULL) {
        (void)esp_websocket_client_stop(s->ws);
        (void)esp_websocket_client_destroy(s->ws);
    }
    if (s->ev != NULL) {
        vEventGroupDelete(s->ev);
    }
    scrub(s->token, sizeof(s->token));
    free(s->rx);
    free(s);
}

static void test_task(void *arg)
{
    session_t *s = (session_t *)arg;
    run(s);
    ESP_LOGI(TAG, "test done: %s", ma_ha_cause_name(s->t.result.cause));
    SemaphoreHandle_t lk = lock_get();
    xSemaphoreTake(lk, portMAX_DELAY);
    if (s_result != NULL) {
        memcpy(s_result, &s->t.result, sizeof(*s_result));
        s_result->state = MA_HA_TEST_DONE;
    }
    xSemaphoreGive(lk);
    /* The test session is closed first, then the live link may reconnect (it was paused for the
     * run), and only then can another test start: a second test's pause is never undone by this
     * one's resume. */
    session_free(s);
    ma_ha_link_resume();
    xSemaphoreTake(lk, portMAX_DELAY);
    s_running = false;
    xSemaphoreGive(lk);
#if CONFIG_FREERTOS_TASK_CREATE_ALLOW_EXT_MEM
    vTaskDeleteWithCaps(NULL);
#else
    vTaskDelete(NULL);
#endif
}

esp_err_t ma_ha_link_test_start(const char *url, const char *token_or_NULL)
{
    if (url == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    SemaphoreHandle_t lk = lock_get();
    xSemaphoreTake(lk, portMAX_DELAY);
    if (s_running) {
        xSemaphoreGive(lk);
        return ESP_ERR_INVALID_STATE;
    }
    s_running = true;
    xSemaphoreGive(lk);

    esp_err_t rc = ESP_ERR_NO_MEM;
    bool given = false;
    bool stored = false;
    bool paused = false;
    session_t *s = alloc_big(sizeof(*s));
    if (s == NULL) {
        goto fail;
    }
    s->rx = alloc_big((size_t)MA_HA_JSON_MAX + 1);
    s->ev = xEventGroupCreate();
    if (s->rx == NULL || s->ev == NULL) {
        goto fail;
    }
    given = token_or_NULL != NULL && token_or_NULL[0] != '\0';
    if (given) {
        if (strlen(token_or_NULL) >= sizeof(s->token)) {
            rc = ESP_ERR_INVALID_ARG;
            goto fail;
        }
        memcpy(s->token, token_or_NULL, strlen(token_or_NULL) + 1);
    } else {
        /* CR-01: the stored token goes to the saved origins only (local or remote). Any other URL
         * reads as "no token": the user must paste one, so the stored token never reaches a host
         * chosen by a request. */
        ma_ha_cfg_view_t *view = calloc(1, sizeof(*view));
        const bool usable = view != NULL && ma_ha_cfg_get(view) == ESP_OK &&
                            ma_ha_token_usable_for(url, view->url_local, view->url_remote);
        free(view);
        stored = usable && ma_ha_cfg_copy_token(s->token, sizeof(s->token)) == ESP_OK;
    }
    ma_ha_cause_t pre = ma_ha_test_precheck(url, given, stored);
    if (pre != MA_HA_CAUSE_OK) {
        rc = (pre == MA_HA_CAUSE_NO_TOKEN) ? ESP_ERR_NOT_FOUND : ESP_ERR_INVALID_ARG;
        goto fail;
    }
    if (strlen(url) >= sizeof(s->url)) {
        rc = ESP_ERR_INVALID_ARG;
        goto fail;
    }
    memcpy(s->url, url, strlen(url) + 1);
    if (!ma_ha_url_validate(s->url, &s->parts)) {
        rc = ESP_ERR_INVALID_ARG;
        goto fail;
    }

    xSemaphoreTake(lk, portMAX_DELAY);
    if (s_result == NULL) {
        s_result = alloc_big(sizeof(*s_result));
    }
    if (s_result != NULL) {
        s_result->state = MA_HA_TEST_RUNNING;
    }
    xSemaphoreGive(lk);
    if (s_result == NULL) {
        goto fail;
    }

    /* CFG-02: the live link steps aside while the test session runs (one connection slot, and no
     * reconnect storm against a server being tested). Resumed by test_task, or below on failure. */
    (void)ma_ha_link_pause();
    paused = true;

    BaseType_t ok;
#if CONFIG_FREERTOS_TASK_CREATE_ALLOW_EXT_MEM
    ok = xTaskCreatePinnedToCoreWithCaps(test_task, "ha_test", TASK_STACK, s, TASK_PRIO, NULL,
                                         tskNO_AFFINITY, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (ok != pdPASS) {
        ok = xTaskCreatePinnedToCoreWithCaps(test_task, "ha_test", TASK_STACK, s, TASK_PRIO, NULL,
                                             tskNO_AFFINITY, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    }
#else
    ok = xTaskCreate(test_task, "ha_test", TASK_STACK, s, TASK_PRIO, NULL);
#endif
    if (ok != pdPASS) {
        s_result->state = MA_HA_TEST_IDLE;
        goto fail;
    }
    return ESP_OK;

fail:
    session_free(s);
    if (paused) {
        ma_ha_link_resume();
    }
    xSemaphoreTake(lk, portMAX_DELAY);
    s_running = false;
    xSemaphoreGive(lk);
    return rc;
}

bool ma_ha_link_test_result(ma_ha_test_result_t *out)
{
    if (out == NULL) {
        return false;
    }
    SemaphoreHandle_t lk = lock_get();
    xSemaphoreTake(lk, portMAX_DELAY);
    if (s_result == NULL) {
        memset(out, 0, sizeof(*out));
    } else {
        memcpy(out, s_result, sizeof(*out));
    }
    xSemaphoreGive(lk);
    return out->state == MA_HA_TEST_DONE;
}
