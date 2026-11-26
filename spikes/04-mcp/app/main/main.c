// SPDX-License-Identifier: Apache-2.0
/*
 * Spike S4, device leg (plan 01-13, FND-04, D-07): can the board speak MCP to Home
 * Assistant's Assist endpoint, and what does the transport cost in RAM?
 *
 * Per transport (http, then https when the provisioning carries an https base URL):
 *   - three repetitions through mcp-c-sdk 2.2.0 (esp_mcp_mgr, HTTP client transport):
 *       init manager and bearer token -> initialize -> tools/list -> the helper pair
 *       (On then Off) -> teardown, with memory marks pre, conn, list, calls, closed;
 *   - one control pass through a plain esp_http_client POST of the same JSON-RPC messages
 *     (initialize, notifications/initialized, tools/list; the helper pair only when the SDK
 *     pair did not complete), so a client fault can be told from a TLS or server fault.
 *
 * What is never done here (D-06, D-08):
 *   - nothing is compiled in: the base URLs, the bearer token, the optional CA and the helper's
 *     name arrive in RAM through spike_wait_config() and are zeroed at the end;
 *   - no URL, host, token or helper attribute is logged (only counts, codes, times, sizes);
 *   - a tools/call is sent only when mcp_policy_check_call() accepts it: provisioning said
 *     allow_call, the tool is exactly intent__HassTurnOn or intent__HassTurnOff, the server
 *     listed that name, and the arguments are built as {name: helper, domain: [input_boolean]}.
 *
 * Log lines: `MCPSPIKE step=.. transport=.. status=.. ok=.. ms=.. body_bytes=..` plus a few
 * extra fields. Memory marks are `MAMEM` lines labelled mcp.<transport><rep>.<point>.
 */
#include <inttypes.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#include "cJSON.h"
#include "esp_attr.h"
#include "esp_crt_bundle.h"
#include "esp_err.h"
#include "esp_http_client.h"
#include "esp_log.h"
#include "esp_mcp_mgr.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "mcp_policy.h"
#include "spike_base.h"

#define REPS 3
#define TIMEOUT_MS 20000
#define ENDPOINT "api/mcp/assist"
#define ENDPOINT_ALT "/api/mcp/assist" /* A8: the one documented alternative form */
#define MAX_LISTED 32
#define LISTED_NAME_MAX 64
#define RAW_BUF_MAX (24 * 1024)
#define HEARTBEAT_MS 30000

static const char *TAG = "MCPSPIKE";

/* ------------------------------------------------------------------------- shared state */

static EXT_RAM_BSS_ATTR char s_raw_buf[RAW_BUF_MAX];
static size_t s_raw_len;   /* bytes kept */
static size_t s_raw_total; /* bytes received, also when the buffer overflowed */

static char s_listed_pool[MAX_LISTED][LISTED_NAME_MAX];
static const char *s_listed[MAX_LISTED];
static size_t s_n_listed;

static vprintf_like_t s_prev_vprintf;
static volatile int s_jsonrpc_version_errors; /* "Invalid JSONRPC version: ..." seen in the log */

static int64_t now_ms(void)
{
    return esp_timer_get_time() / 1000;
}

/* Count the SDK's `Invalid JSONRPC version` error (esp-iot-solution #761) while passing every
 * line on unchanged. The text stays verbatim in the captured device log. */
static int log_hook(const char *fmt, va_list ap)
{
    char line[128];
    va_list copy;
    va_copy(copy, ap);
    const int n = vsnprintf(line, sizeof line, fmt, copy);
    va_end(copy);
    if (n > 0 && strstr(line, "Invalid JSONRPC version") != NULL) {
        s_jsonrpc_version_errors++;
    }
    return s_prev_vprintf != NULL ? s_prev_vprintf(fmt, ap) : vprintf(fmt, ap);
}

/* ------------------------------------------------------------------ tools/list and results */

static void listed_reset(void)
{
    s_n_listed = 0;
    memset(s_listed_pool, 0, sizeof s_listed_pool);
}

/* `tools` is the array of a tools/list result. Names are kept for the call gate, never logged. */
static void listed_collect(const cJSON *tools)
{
    listed_reset();
    const cJSON *tool = NULL;
    cJSON_ArrayForEach(tool, tools)
    {
        const cJSON *name = cJSON_GetObjectItemCaseSensitive(tool, "name");
        if (cJSON_IsString(name) && name->valuestring != NULL && s_n_listed < MAX_LISTED
                && strlen(name->valuestring) < LISTED_NAME_MAX) {
            strcpy(s_listed_pool[s_n_listed], name->valuestring);
            s_listed[s_n_listed] = s_listed_pool[s_n_listed];
            s_n_listed++;
        }
    }
}

static bool is_listed(const char *name)
{
    for (size_t i = 0; i < s_n_listed; ++i) {
        if (strcmp(s_listed[i], name) == 0) {
            return true;
        }
    }
    return false;
}

typedef enum { KIND_INIT, KIND_LIST, KIND_CALL } step_kind_t;

typedef struct {
    step_kind_t kind;
    bool called;     /* the response callback ran */
    int code;        /* its error_code: 0 or 1 result, negative JSON-RPC error, positive esp_err */
    size_t bytes;    /* length of what it delivered */
    int is_error;    /* tools/call: result.isError, -1 unknown */
    char text[100];  /* the server's error text when code < 0, else empty */
} step_t;

static void copy_text(char *dst, size_t cap, const char *src)
{
    size_t o = 0;
    for (size_t i = 0; src != NULL && src[i] != '\0' && o + 1 < cap; ++i) {
        const unsigned char c = (unsigned char)src[i];
        dst[o++] = (c < 0x20 || c == 0x7f || c == '"') ? ' ' : (char)c;
    }
    dst[o] = '\0';
}

/* Result `body` (the result object for the SDK, the whole message for the raw client). */
static void digest(step_t *st, const cJSON *result)
{
    if (st->kind == KIND_LIST) {
        listed_collect(cJSON_GetObjectItemCaseSensitive(result, "tools"));
    } else if (st->kind == KIND_CALL) {
        const cJSON *flag = cJSON_GetObjectItemCaseSensitive(result, "isError");
        st->is_error = cJSON_IsBool(flag) ? (cJSON_IsTrue(flag) ? 1 : 0) : -1;
    }
}

static esp_err_t on_response(int code, const char *ep, const char *resp, void *user, uint32_t id)
{
    (void)ep;
    (void)id;
    step_t *st = user;
    if (st == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    st->called = true;
    st->code = code;
    st->bytes = resp != NULL ? strlen(resp) : 0;
    if (code < 0) {
        copy_text(st->text, sizeof st->text, resp);
    } else if ((code == 0 || code == 1) && resp != NULL && resp[0] != '\0'
               && st->kind != KIND_INIT) {
        cJSON *result = cJSON_Parse(resp);
        if (result != NULL) {
            digest(st, result);
            cJSON_Delete(result);
        }
    }
    return ESP_OK;
}

static void log_step(const char *step, const char *transport, const char *path, int status, bool ok,
                     int64_t ms, size_t body_bytes, const char *extra_fmt, ...)
    __attribute__((format(printf, 8, 9)));

static void log_step(const char *step, const char *transport, const char *path, int status, bool ok,
                     int64_t ms, size_t body_bytes, const char *extra_fmt, ...)
{
    char extra[96];
    va_list ap;
    va_start(ap, extra_fmt);
    vsnprintf(extra, sizeof extra, extra_fmt, ap);
    va_end(ap);
    ESP_LOGI(TAG, "MCPSPIKE step=%s transport=%s status=%d ok=%d ms=%" PRId64 " body_bytes=%u path=%s%s%s",
             step, transport, status, ok ? 1 : 0, ms, (unsigned)body_bytes, path,
             extra[0] != '\0' ? " " : "", extra);
}

/* ---------------------------------------------------------------- the SDK path (3 reps) */

typedef struct {
    const char *name;  /* "http" or "https" */
    const char *base;  /* scheme://host[:port], from the provisioning; never logged */
} transport_t;

static void sdk_step_log(const char *name, const char *transport, const step_t *st, esp_err_t err,
                         int64_t ms)
{
    const bool ok = err == ESP_OK && st->called && (st->code == 0 || st->code == 1)
                    && st->is_error != 1;
    log_step(name, transport, "sdk", st->called ? st->code : -1, ok, ms, st->bytes,
             "err=%s cb=%d is_error=%d text=\"%s\"", esp_err_to_name(err), st->called ? 1 : 0,
             st->is_error, st->text);
}

static bool sdk_ok(const step_t *st, esp_err_t err)
{
    return err == ESP_OK && st->called && (st->code == 0 || st->code == 1) && st->is_error != 1;
}

/* One helper call through the SDK. Returns true when it completed without isError. */
static bool sdk_call(esp_mcp_mgr_handle_t mgr, const char *endpoint, const char *transport,
                     const char *tool, const spike_config_t *cfg)
{
    const char *step = strcmp(tool, MCP_TOOL_ON) == 0 ? "call_on" : "call_off";
    const mcp_policy_t verdict = mcp_policy_check_call(cfg->allow_call, tool, s_listed, s_n_listed,
                                                       cfg->helper_name);
    if (verdict != MCP_POLICY_OK) {
        log_step(step, transport, "sdk", -1, false, 0, 0, "refused=%d", (int)verdict);
        return false;
    }
    char args[200];
    if (!mcp_policy_call_args(args, sizeof args, cfg->helper_name)) {
        log_step(step, transport, "sdk", -1, false, 0, 0, "refused=args");
        return false;
    }
    step_t st = {.kind = KIND_CALL, .is_error = -1};
    esp_mcp_mgr_req_t req = {.ep_name = endpoint, .cb = on_response, .user_ctx = &st,
                             .u.call = {.tool_name = tool, .args_json = args}};
    const int64_t t0 = now_ms();
    const esp_err_t err = esp_mcp_mgr_post_tools_call(mgr, &req);
    sdk_step_log(step, transport, &st, err, now_ms() - t0);
    return sdk_ok(&st, err);
}

/* One repetition. Returns 1 when `initialize` produced no response at all and the caller may
 * try the alternative endpoint form (A8); otherwise 0. `calls_ok` is set when both helper
 * calls completed. */
static int sdk_rep(const transport_t *tp, const spike_config_t *cfg, int rep, const char *endpoint,
                   bool *calls_ok)
{
    char label[24];
    char tname[16];
    snprintf(tname, sizeof tname, "%s%d", tp->name, rep);
    snprintf(label, sizeof label, "%s.pre", tname);
    spike_mark(label);

    esp_http_client_config_t hc = {
        .url = tp->base,
        .timeout_ms = TIMEOUT_MS,
        .keep_alive_enable = true,
        .cert_pem = cfg->ca_pem[0] != '\0' ? cfg->ca_pem : NULL,
    };
    esp_mcp_mgr_config_t mc = {.transport = esp_mcp_transport_http_client, .config = &hc};
    esp_mcp_mgr_handle_t mgr = 0;

    int64_t t0 = now_ms();
    esp_err_t err = esp_mcp_mgr_init(mc, &mgr);
    if (err == ESP_OK) {
        err = esp_mcp_mgr_start(mgr);
    }
    if (err == ESP_OK) {
        err = esp_mcp_mgr_register_endpoint(mgr, endpoint, NULL);
    }
    if (err == ESP_OK) {
        err = esp_mcp_mgr_set_bearer_token(mgr, cfg->token);
    }
    log_step("mgr_setup", tp->name, "sdk", (int)err, err == ESP_OK, now_ms() - t0, 0, "err=%s rep=%d",
             esp_err_to_name(err), rep);
    int retry_alt = 0;
    if (err != ESP_OK) {
        if (mgr != 0) {
            esp_mcp_mgr_stop(mgr);
            esp_mcp_mgr_deinit(mgr);
        }
        return 0;
    }

    step_t init = {.kind = KIND_INIT, .is_error = -1};
    esp_mcp_mgr_req_t req = {.ep_name = endpoint, .cb = on_response, .user_ctx = &init,
                             .u.init = {.name = "mosaico-spike", .version = "0"}};
    t0 = now_ms();
    err = esp_mcp_mgr_post_info_init(mgr, &req);
    sdk_step_log("initialize", tp->name, &init, err, now_ms() - t0);
    snprintf(label, sizeof label, "%s.conn", tname);
    spike_mark(label);

    if (sdk_ok(&init, err)) {
        step_t list = {.kind = KIND_LIST, .is_error = -1};
        esp_mcp_mgr_req_t lreq = {.ep_name = endpoint, .cb = on_response, .user_ctx = &list,
                                  .u.list = {.cursor = NULL, .limit = -1}};
        t0 = now_ms();
        err = esp_mcp_mgr_post_tools_list(mgr, &lreq);
        sdk_step_log("tools_list", tp->name, &list, err, now_ms() - t0);
        ESP_LOGI(TAG, "MCPSPIKE step=tools_listed transport=%s path=sdk tools=%u has_on=%d has_off=%d",
                 tp->name, (unsigned)s_n_listed, is_listed(MCP_TOOL_ON) ? 1 : 0,
                 is_listed(MCP_TOOL_OFF) ? 1 : 0);
        snprintf(label, sizeof label, "%s.list", tname);
        spike_mark(label);

        if (sdk_ok(&list, err) && cfg->allow_call) {
            const bool on = sdk_call(mgr, endpoint, tp->name, MCP_TOOL_ON, cfg);
            /* the Off call is always attempted after an On attempt, so the helper never stays on */
            const bool off = sdk_call(mgr, endpoint, tp->name, MCP_TOOL_OFF, cfg);
            *calls_ok = on && off;
        }
    } else if (!init.called) {
        retry_alt = 1;
    }
    snprintf(label, sizeof label, "%s.calls", tname);
    spike_mark(label);

    t0 = now_ms();
    esp_mcp_mgr_stop(mgr);
    esp_mcp_mgr_deinit(mgr);
    log_step("teardown", tp->name, "sdk", 0, true, now_ms() - t0, 0, "rep=%d", rep);
    snprintf(label, sizeof label, "%s.closed", tname);
    spike_mark(label);
    return retry_alt;
}

/* ------------------------------------------------------------------ the raw control path */

static esp_err_t raw_event(esp_http_client_event_t *evt)
{
    if (evt->event_id == HTTP_EVENT_ON_DATA && evt->data != NULL && evt->data_len > 0) {
        s_raw_total += (size_t)evt->data_len;
        const size_t room = RAW_BUF_MAX - 1 - s_raw_len;
        const size_t take = (size_t)evt->data_len < room ? (size_t)evt->data_len : room;
        memcpy(s_raw_buf + s_raw_len, evt->data, take);
        s_raw_len += take;
        s_raw_buf[s_raw_len] = '\0';
    }
    return ESP_OK;
}

/* POST one JSON-RPC message. Returns the esp_err of the transfer; `status` is the HTTP status. */
static esp_err_t raw_post(esp_http_client_handle_t client, const char *body, int *status)
{
    s_raw_len = 0;
    s_raw_total = 0;
    s_raw_buf[0] = '\0';
    esp_http_client_set_post_field(client, body, (int)strlen(body));
    const esp_err_t err = esp_http_client_perform(client);
    *status = esp_http_client_get_status_code(client);
    return err;
}

static void raw_step(esp_http_client_handle_t client, const char *transport, const char *step,
                     step_kind_t kind, const char *body, int expect_status, bool *ok_out)
{
    int status = 0;
    const int64_t t0 = now_ms();
    const esp_err_t err = raw_post(client, body, &status);
    const int64_t ms = now_ms() - t0;
    int is_error = -1;
    if (err == ESP_OK && status == 200 && (kind == KIND_LIST || kind == KIND_CALL)) {
        cJSON *msg = cJSON_Parse(s_raw_buf);
        if (msg != NULL) {
            step_t st = {.kind = kind, .is_error = -1};
            digest(&st, cJSON_GetObjectItemCaseSensitive(msg, "result"));
            is_error = st.is_error;
            cJSON_Delete(msg);
        }
    }
    const bool ok = err == ESP_OK && status == expect_status && is_error != 1;
    log_step(step, transport, "raw", status, ok, ms, s_raw_total, "err=%s is_error=%d",
             esp_err_to_name(err), is_error);
    if (ok_out != NULL) {
        *ok_out = ok;
    }
}

static void raw_pass(const transport_t *tp, const spike_config_t *cfg, bool need_calls)
{
    char label[24];
    char tname[16];
    snprintf(tname, sizeof tname, "%sraw", tp->name);
    snprintf(label, sizeof label, "%s.pre", tname);
    spike_mark(label);

    char url[SPIKE_URL_MAX + 24];
    snprintf(url, sizeof url, "%s/%s", tp->base, ENDPOINT);
    esp_http_client_config_t hc = {
        .url = url,
        .method = HTTP_METHOD_POST,
        .timeout_ms = TIMEOUT_MS,
        .keep_alive_enable = true,
        .disable_auto_redirect = true, /* never follow a redirect to another host with a token */
        .event_handler = raw_event,
        .cert_pem = cfg->ca_pem[0] != '\0' ? cfg->ca_pem : NULL,
        .crt_bundle_attach = esp_crt_bundle_attach,
    };
    esp_http_client_handle_t client = esp_http_client_init(&hc);
    if (client == NULL) {
        log_step("raw_init", tp->name, "raw", -1, false, 0, 0, "err=no_client");
        return;
    }
    char header[SPIKE_TOKEN_MAX + 8];
    snprintf(header, sizeof header, "Bearer %s", cfg->token);
    esp_http_client_set_header(client, "Authorization", header);
    spike_zero(header, sizeof header);
    esp_http_client_set_header(client, "Content-Type", "application/json");
    esp_http_client_set_header(client, "Accept", "application/json, text/event-stream");

    bool init_ok = false;
    raw_step(client, tp->name, "initialize", KIND_INIT,
             "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"initialize\",\"params\":{\"protocolVersion\":"
             "\"2025-11-25\",\"capabilities\":{},\"clientInfo\":{\"name\":\"mosaico-spike\","
             "\"version\":\"0\"}}}",
             200, &init_ok);
    snprintf(label, sizeof label, "%s.conn", tname);
    spike_mark(label);
    if (init_ok) {
        raw_step(client, tp->name, "initialized", KIND_INIT,
                 "{\"jsonrpc\":\"2.0\",\"method\":\"notifications/initialized\"}", 202, NULL);
        bool list_ok = false;
        raw_step(client, tp->name, "tools_list", KIND_LIST,
                 "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/list\"}", 200, &list_ok);
        if (list_ok && need_calls && cfg->allow_call) {
            static const char *const tools[2] = {MCP_TOOL_ON, MCP_TOOL_OFF};
            for (int i = 0; i < 2; ++i) {
                char args[200];
                char body[420];
                const mcp_policy_t verdict = mcp_policy_check_call(cfg->allow_call, tools[i], s_listed,
                                                                   s_n_listed, cfg->helper_name);
                if (verdict != MCP_POLICY_OK || !mcp_policy_call_args(args, sizeof args, cfg->helper_name)) {
                    log_step(i == 0 ? "call_on" : "call_off", tp->name, "raw", -1, false, 0, 0,
                             "refused=%d", (int)verdict);
                    continue;
                }
                snprintf(body, sizeof body,
                         "{\"jsonrpc\":\"2.0\",\"id\":%d,\"method\":\"tools/call\",\"params\":{\"name\":"
                         "\"%s\",\"arguments\":%s}}",
                         3 + i, tools[i], args);
                raw_step(client, tp->name, i == 0 ? "call_on" : "call_off", KIND_CALL, body, 200, NULL);
            }
        }
    }
    snprintf(label, sizeof label, "%s.calls", tname);
    spike_mark(label);
    esp_http_client_cleanup(client);
    snprintf(label, sizeof label, "%s.closed", tname);
    spike_mark(label);
}

/* -------------------------------------------------------------------------- one transport */

static void run_transport(const char *name, const char *base, const spike_config_t *cfg)
{
    if (base[0] == '\0') {
        ESP_LOGI(TAG, "MCPSPIKE step=transport transport=%s status=-1 ok=0 ms=0 body_bytes=0 skipped=no_url",
                 name);
        return;
    }
    const transport_t tp = {.name = name, .base = base};
    bool calls_ok = false;
    const char *endpoint = ENDPOINT;
    for (int rep = 1; rep <= REPS; ++rep) {
        const int alt = sdk_rep(&tp, cfg, rep, endpoint, &calls_ok);
        if (alt != 0 && endpoint == ENDPOINT) {
            ESP_LOGW(TAG, "MCPSPIKE step=endpoint_alt transport=%s status=-1 ok=0 ms=0 body_bytes=0 try=leading_slash",
                     name);
            endpoint = ENDPOINT_ALT; /* exactly one alternative, recorded; the repetition is redone */
            rep--;
        }
    }
    raw_pass(&tp, cfg, !calls_ok);
    ESP_LOGI(TAG, "MCPSPIKE step=transport_done transport=%s status=0 ok=%d ms=0 body_bytes=0 endpoint=%s jsonrpc_version_errors=%d",
             name, calls_ok ? 1 : 0, endpoint == ENDPOINT ? "plain" : "alt", s_jsonrpc_version_errors);
}

/* -------------------------------------------------------------------------- self test */

static void self_test(void)
{
    static const char *const listed[] = {MCP_TOOL_ON, MCP_TOOL_OFF, "homeassistant__GetLiveContext"};
    int passed = 0;
    int total = 0;
#define CHECK(cond)         \
    do {                    \
        total++;            \
        if (cond) {         \
            passed++;       \
        }                   \
    } while (0)
    CHECK(mcp_policy_check_call(true, MCP_TOOL_ON, listed, 3, "made up helper") == MCP_POLICY_OK);
    CHECK(mcp_policy_check_call(true, MCP_TOOL_OFF, listed, 3, "made up helper") == MCP_POLICY_OK);
    CHECK(mcp_policy_check_call(false, MCP_TOOL_ON, listed, 3, "x") == MCP_POLICY_NOT_ARMED);
    CHECK(mcp_policy_check_call(true, "HassTurnOn", listed, 3, "x") == MCP_POLICY_TOOL_REFUSED);
    CHECK(mcp_policy_check_call(true, "homeassistant__GetLiveContext", listed, 3, "x")
          == MCP_POLICY_TOOL_REFUSED);
    CHECK(mcp_policy_check_call(true, MCP_TOOL_ON, listed, 0, "x") == MCP_POLICY_NOT_LISTED);
    char args[96];
    CHECK(mcp_policy_call_args(args, sizeof args, "made \"up\" helper"));
    cJSON *parsed = cJSON_Parse(args);
    const cJSON *name = parsed != NULL ? cJSON_GetObjectItemCaseSensitive(parsed, "name") : NULL;
    CHECK(cJSON_IsString(name) && strcmp(name->valuestring, "made \"up\" helper") == 0);
    cJSON_Delete(parsed);
#undef CHECK
    ESP_LOGI(TAG, "MCPSPIKE selftest policy=%d/%d sdk=mcp-c-sdk-2.2.0", passed, total);
}

/* ------------------------------------------------------------------------------- app_main */

void app_main(void)
{
    spike_base_start("mcp");
    s_prev_vprintf = esp_log_set_vprintf(log_hook);
    ESP_LOGI(TAG, "MCPSPIKE ready");
    self_test();

    if (spike_wifi_start() == ESP_OK) {
        static spike_config_t cfg; /* RAM only, in BSS, never flash */
        const esp_err_t got = spike_wait_config(&cfg);
        if (got == ESP_OK) {
            ESP_LOGI(TAG, "MCPSPIKE provisioned http=%d https=%d ca=%d allow_call=%d helper=%d token=%d",
                     cfg.url_http[0] != '\0', cfg.url_https[0] != '\0', cfg.ca_pem[0] != '\0',
                     cfg.allow_call ? 1 : 0, cfg.helper_name[0] != '\0', cfg.token[0] != '\0');
            run_transport("http", cfg.url_http, &cfg);
            run_transport("https", cfg.url_https, &cfg);
            ESP_LOGI(TAG, "MCPSPIKE done jsonrpc_version_errors=%d", s_jsonrpc_version_errors);
        } else {
            ESP_LOGW(TAG, "MCPSPIKE provisioning_failed err=%s", esp_err_to_name(got));
        }
        spike_zero(&cfg, sizeof cfg);
    } else {
        ESP_LOGW(TAG, "MCPSPIKE wifi_unavailable");
    }

    for (uint32_t beat = 1;; ++beat) {
        vTaskDelay(pdMS_TO_TICKS(HEARTBEAT_MS));
        ESP_LOGI(TAG, "MCPSPIKE heartbeat n=%" PRIu32, beat);
        spike_mark("hb");
    }
}
