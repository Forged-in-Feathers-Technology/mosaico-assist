/* ma_ha_tools_cap: the cap_ha_tools group (RTR-05). See ma_ha_tools.h. */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cJSON.h"
#include "claw_cap.h"
#include "esp_attr.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "ma_ha_cfg.h"
#include "ma_ha_mcp_client.h"
#include "ma_ha_tools.h"
#include "ma_ha_tools_gate.h"
#include "ma_ha_tools_line.h"
#include "ma_ha_tools_snapshot.h"
#include "ma_memprobe.h"

#define TAG "ma_ha_tools"

#define MAX_TOOLS     64
#define NAME_CAP      80      /* longest listed tool name kept, with the NUL */
#define OUT_MAX       4096    /* the most a tool returns to the model, in bytes */
#define CATALOG_CAP   4096
#define ARGS_MAX      4096    /* the longest arguments object accepted from the model */
#define ARGS_SLACK    2048    /* room for the gate's rewritten domain list */
#define DESC_CUT      120
#define PROP_LIST_MAX 160

/* The tools of the current voice request, cached so a second call in the same request does not list
 * again. Large, so it lives in PSRAM. */
typedef struct {
    uint32_t req_id;
    bool loaded;
    esp_err_t list_err;
    size_t n;
    char names[MAX_TOOLS][NAME_CAP];
    ma_ha_gate_tool_t table[MAX_TOOLS];
    char catalog[CATALOG_CAP + 1];
} req_t;

static EXT_RAM_BSS_ATTR req_t s_req;
static volatile bool s_stale = true;   /* set by request_end: the next call starts a new request */
static ma_ha_tools_observer_t s_observer;
static void *s_observer_ctx;
static uint32_t s_call_seq;

void ma_ha_tools_set_observer(ma_ha_tools_observer_t cb, void *ctx)
{
    s_observer_ctx = ctx;
    s_observer = cb;
}

static void emit(uint32_t request_id, const ma_ha_line_t *line)
{
    ma_ha_tools_observer_t cb = s_observer;
    if (cb != NULL && line != NULL) {
        cb(request_id, line, s_observer_ctx);
    }
}

/* ---- small helpers ---------------------------------------------------------------------- */

static uint32_t now_ms(void)
{
    return (uint32_t)(esp_timer_get_time() / 1000);
}

/* The longest prefix of s of at most max bytes that does not split a UTF-8 sequence. */
static size_t utf8_prefix(const char *s, size_t len, size_t max)
{
    if (len <= max) {
        return len;
    }
    size_t n = max;
    while (n > 0 && ((unsigned char)s[n] & 0xC0) == 0x80) {
        n--;
    }
    return n;
}

static const char *verdict_name(ma_ha_gate_verdict_t v)
{
    switch (v) {
    case MA_HA_GATE_OK: return "ok";
    case MA_HA_GATE_READ: return "read";
    case MA_HA_GATE_BLOCKED: return "blocked";
    case MA_HA_GATE_NOT_LISTED: return "not_listed";
    case MA_HA_GATE_BAD_ARGS: return "bad_args";
    case MA_HA_GATE_NO_SNAPSHOT: return "no_snapshot";
    }
    return "?";
}

/* The fixed sentence for a client failure. Never carries an error value, address or credential. */
static const char *fail_sentence(esp_err_t err)
{
    switch (err) {
    case MA_HA_MCP_ERR_NO_CONFIG:
        return "Home Assistant is not set up on this device.";
    case MA_HA_MCP_ERR_UNAUTHORIZED:
    case MA_HA_MCP_ERR_FORBIDDEN:
        return "Home Assistant refused this device's access.";
    case MA_HA_MCP_ERR_NOT_FOUND:
        return "Home Assistant's MCP Server integration is not available.";
    case MA_HA_MCP_ERR_TIMEOUT:
    case MA_HA_MCP_ERR_TRANSPORT:
        return "Home Assistant could not be reached.";
    case ESP_ERR_NO_MEM:
        return "The device is out of memory for this call.";
    default:
        return "Home Assistant returned an unexpected answer.";
    }
}

/* "Blocked: locks are not enabled on this device." for the gate's blocked domain. */
static void blocked_sentence(const char *domain, char *out, size_t cap)
{
    const char *words = "that action";
    if (strcmp(domain, "lock") == 0) {
        words = "locks";
    } else if (strcmp(domain, "alarm_control_panel") == 0) {
        words = "alarm panels";
    } else if (strcmp(domain, "cover") == 0) {
        words = "covers";
    } else if (strcmp(domain, "script") == 0) {
        words = "scripts";
    } else if (strcmp(domain, "scene") == 0) {
        words = "scenes";
    } else if (strcmp(domain, "button") == 0 || strcmp(domain, "input_button") == 0) {
        words = "buttons";
    } else if (strcmp(domain, "automation") == 0) {
        words = "automations";
    }
    snprintf(out, cap, "Blocked: %s %s not enabled on this device.", words,
             strcmp(words, "that action") == 0 ? "is" : "are");
}

/* ---- the tool list of the request ------------------------------------------------------------ */

static bool name_plain(const char *s)
{
    if (s == NULL || s[0] == '\0') {
        return false;
    }
    for (; *s != '\0'; s++) {
        const char c = *s;
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' ||
              c == '-' || c == '.')) {
            return false;
        }
    }
    return true;
}

/* One catalog line: name - description (cut), args: a,b. */
static void catalog_line(const cJSON *tool, const char *name, char *out, size_t cap)
{
    const cJSON *d = cJSON_GetObjectItemCaseSensitive((cJSON *)tool, "description");
    const char *desc = cJSON_IsString(d) && d->valuestring != NULL ? d->valuestring : "";
    char short_desc[DESC_CUT + 1];
    const size_t dn = utf8_prefix(desc, strlen(desc), DESC_CUT);
    memcpy(short_desc, desc, dn);
    short_desc[dn] = '\0';
    for (size_t i = 0; i < dn; i++) {
        if ((unsigned char)short_desc[i] < 0x20) {
            short_desc[i] = ' ';
        }
    }
    char props[PROP_LIST_MAX];
    props[0] = '\0';
    const cJSON *schema = cJSON_GetObjectItemCaseSensitive((cJSON *)tool, "inputSchema");
    const cJSON *p = cJSON_GetObjectItemCaseSensitive((cJSON *)schema, "properties");
    size_t off = 0;
    for (const cJSON *it = cJSON_IsObject(p) ? p->child : NULL; it != NULL; it = it->next) {
        if (it->string == NULL || !name_plain(it->string)) {
            continue;
        }
        const size_t l = strlen(it->string);
        if (off + l + 2 > sizeof(props)) {
            break;
        }
        if (off > 0) {
            props[off++] = ',';
        }
        memcpy(props + off, it->string, l);
        off += l;
        props[off] = '\0';
    }
    snprintf(out, cap, "%s - %s%s%s\n", name, short_desc, props[0] != '\0' ? " (args: " : "", props);
    if (props[0] != '\0') {
        const size_t n = strlen(out);
        if (n + 2 <= cap && n > 0 && out[n - 1] == '\n') {
            out[n - 1] = ')';
            out[n] = '\n';
            out[n + 1] = '\0';
        }
    }
}

/* Parse a tools/list body into the request cache. */
static esp_err_t cache_tools(const char *body)
{
    cJSON *root = cJSON_Parse(body);
    if (root == NULL) {
        return MA_HA_MCP_ERR_PROTOCOL;
    }
    const cJSON *result = cJSON_GetObjectItemCaseSensitive(root, "result");
    const cJSON *tools = cJSON_GetObjectItemCaseSensitive((cJSON *)result, "tools");
    if (!cJSON_IsArray(tools)) {
        cJSON_Delete(root);
        return MA_HA_MCP_ERR_PROTOCOL;
    }
    s_req.n = 0;
    s_req.catalog[0] = '\0';
    size_t off = 0;
    size_t hidden = 0;
    const cJSON *t;
    cJSON_ArrayForEach(t, tools)
    {
        const cJSON *nm = cJSON_GetObjectItemCaseSensitive((cJSON *)t, "name");
        if (!cJSON_IsString(nm) || !name_plain(nm->valuestring) || strlen(nm->valuestring) >= NAME_CAP ||
            s_req.n >= MAX_TOOLS) {
            continue;   /* an unlisted tool can never be called: the gate answers NOT_LISTED */
        }
        const size_t i = s_req.n++;
        strlcpy(s_req.names[i], nm->valuestring, NAME_CAP);
        const cJSON *schema = cJSON_GetObjectItemCaseSensitive((cJSON *)t, "inputSchema");
        const cJSON *props = cJSON_GetObjectItemCaseSensitive((cJSON *)schema, "properties");
        s_req.table[i].name = s_req.names[i];
        s_req.table[i].has_domain = cJSON_GetObjectItemCaseSensitive((cJSON *)props, "domain") != NULL;

        char line[NAME_CAP + DESC_CUT + PROP_LIST_MAX + 24];
        catalog_line(t, s_req.names[i], line, sizeof(line));
        const size_t ll = strlen(line);
        if (off + ll + 32 <= CATALOG_CAP) {   /* 32 bytes stay free for the trailer */
            memcpy(s_req.catalog + off, line, ll + 1);
            off += ll;
        } else {
            hidden++;
        }
    }
    if (hidden > 0) {
        snprintf(s_req.catalog + off, CATALOG_CAP + 1 - off, "+%u more tools not shown\n", (unsigned)hidden);
    }
    cJSON_Delete(root);
    return ESP_OK;
}

static void begin_request(uint32_t request_id)
{
    if (s_stale || s_req.req_id != request_id) {
        ma_ha_mcp_close();
        memset(&s_req, 0, sizeof(s_req));
        s_req.req_id = request_id;
        s_stale = false;
    }
}

/* Open the handle (marking the heap on the first open of a request) and list once. */
static esp_err_t ensure_list(void)
{
    if (s_req.loaded) {
        return s_req.list_err;
    }
    ma_mem_mark("tool.pre");
    esp_err_t err = ma_ha_mcp_open();
    ma_mem_mark("tool.post");
    if (err == ESP_OK) {
        char *body = NULL;
        size_t len = 0;
        err = ma_ha_mcp_list(&body, &len);
        if (err == ESP_OK) {
            err = cache_tools(body);
        }
        free(body);
    }
    s_req.loaded = true;
    s_req.list_err = err;
    return err;
}

/* ---- logging ---------------------------------------------------------------------------- */

static void log_call(const char *verdict, int http, uint32_t ms, size_t out_len, unsigned stack_pre)
{
    ESP_LOGI(TAG, "MATOOL call=%u verdict=%s http=%d ms=%u out=%u stack_hw=%u stack_pre=%u",
             (unsigned)++s_call_seq, verdict, http, (unsigned)ms, (unsigned)out_len,
             (unsigned)uxTaskGetStackHighWaterMark(NULL), stack_pre);
}

/* Copy text to output on a UTF-8 boundary, at most OUT_MAX bytes. Returns the bytes written. */
static size_t put_output(char *output, size_t output_size, const char *text)
{
    if (output == NULL || output_size == 0) {
        return 0;
    }
    size_t cap = output_size - 1 < OUT_MAX ? output_size - 1 : OUT_MAX;
    const size_t n = utf8_prefix(text, strlen(text), cap);
    memcpy(output, text, n);
    output[n] = '\0';
    return n;
}

/* ---- ha_list_tools ---------------------------------------------------------------------- */

static esp_err_t list_execute(const char *input_json, const claw_cap_call_context_t *ctx, char *output,
                              size_t output_size)
{
    (void)input_json;
    const unsigned stack_pre = (unsigned)uxTaskGetStackHighWaterMark(NULL);
    const uint32_t t0 = now_ms();
    begin_request(ctx != NULL ? ctx->request_id : 0);
    const esp_err_t err = ensure_list();
    size_t n;
    if (err != ESP_OK) {
        n = put_output(output, output_size, fail_sentence(err));
        log_call("list_failed", ma_ha_mcp_last_status(), now_ms() - t0, n, stack_pre);
        return ESP_FAIL;
    }
    n = put_output(output, output_size, s_req.catalog[0] != '\0' ? s_req.catalog : "No tools are available.");
    log_call("list", ma_ha_mcp_last_status(), now_ms() - t0, n, stack_pre);
    return ESP_OK;
}

/* ---- ha_call_tool ----------------------------------------------------------------------- */

/* The first text block of a tools/call answer. NULL when there is none. *is_error and *rpc_error
 * are set from the answer. The returned pointer is valid until root is deleted. */
static const char *result_text(const cJSON *root, bool *is_error, bool *rpc_error)
{
    *is_error = false;
    *rpc_error = cJSON_GetObjectItemCaseSensitive((cJSON *)root, "error") != NULL;
    const cJSON *result = cJSON_GetObjectItemCaseSensitive((cJSON *)root, "result");
    if (!cJSON_IsObject(result)) {
        *rpc_error = true;
        return NULL;
    }
    *is_error = cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive((cJSON *)result, "isError"));
    const cJSON *content = cJSON_GetObjectItemCaseSensitive((cJSON *)result, "content");
    const cJSON *c;
    cJSON_ArrayForEach(c, content)
    {
        const cJSON *tx = cJSON_GetObjectItemCaseSensitive((cJSON *)c, "text");
        if (cJSON_IsString(tx) && tx->valuestring != NULL) {
            return tx->valuestring;
        }
    }
    return NULL;
}

/* ---- the entity snapshot ----------------------------------------------------------------- */

#define SNAP_TTL_MS    300000   /* a snapshot older than this is fetched again */
#define SNAP_RETRY_MS  30000    /* after a failed fetch, no new try before this */
#define SNAP_OUT_MAX   3072
#define LIVE_TOOL      "homeassistant__GetLiveContext"
#define GATE_DOMAINS   MA_HA_SNAP_MAX_DOMAINS

static EXT_RAM_BSS_ATTR ma_ha_snapshot_t s_snap;   /* about 56 KB, in PSRAM */
static bool s_snap_ok_valid;
static int64_t s_snap_ok_ms;
static bool s_snap_fail_valid;
static int64_t s_snap_fail_ms;
static SemaphoreHandle_t s_snap_mu;
static StaticSemaphore_t s_snap_mu_storage;
static portMUX_TYPE s_snap_mu_init = portMUX_INITIALIZER_UNLOCKED;

static int64_t now64(void)
{
    return esp_timer_get_time() / 1000;
}

static bool snap_lock(void)
{
    if (s_snap_mu == NULL) {
        portENTER_CRITICAL(&s_snap_mu_init);
        if (s_snap_mu == NULL) {
            s_snap_mu = xSemaphoreCreateMutexStatic(&s_snap_mu_storage);
        }
        portEXIT_CRITICAL(&s_snap_mu_init);
    }
    return s_snap_mu != NULL && xSemaphoreTake(s_snap_mu, pdMS_TO_TICKS(20000)) == pdTRUE;
}

static void snap_unlock(void)
{
    xSemaphoreGive(s_snap_mu);
}

/* Fetch GetLiveContext and rebuild the snapshot (lock held). A failed fetch keeps the old content:
 * its domain set can only be smaller than the home's, which blocks more, never less. */
static void snap_refresh_locked(void)
{
    const uint32_t t0 = now_ms();
    char *body = NULL;
    size_t blen = 0;
    int parsed = -1;
    esp_err_t err = ma_ha_mcp_open();
    if (err == ESP_OK) {
        err = ma_ha_mcp_call(LIVE_TOOL, "{}", &body, &blen);
    }
    if (err == ESP_OK) {
        cJSON *root = cJSON_Parse(body);
        bool is_error = false;
        bool rpc_error = false;
        const char *text = root != NULL ? result_text(root, &is_error, &rpc_error) : NULL;
        if (text != NULL && !is_error && !rpc_error) {
            parsed = ma_ha_snapshot_parse(text, strlen(text), &s_snap);
        }
        cJSON_Delete(root);
    }
    free(body);
    const int64_t now = now64();
    if (parsed >= 0) {
        s_snap_ok_valid = true;
        s_snap_ok_ms = now;
        s_snap_fail_valid = false;
    } else {
        s_snap_fail_valid = true;
        s_snap_fail_ms = now;
    }
    ESP_LOGI(TAG, "MASNAP refresh=%s entries=%d domains=%u http=%d ms=%u", parsed >= 0 ? "ok" : "failed",
             parsed, (unsigned)s_snap.n_domains, ma_ha_mcp_last_status(), (unsigned)(now_ms() - t0));
}

static void snap_ensure_locked(void)
{
    const int64_t now = now64();
    if (s_snap_ok_valid && now - s_snap_ok_ms <= SNAP_TTL_MS) {
        return;
    }
    if (s_snap_fail_valid && now - s_snap_fail_ms < SNAP_RETRY_MS) {
        return;
    }
    snap_refresh_locked();
}

/* Copy the domain set for the gate into blob (GATE_DOMAINS x MA_HA_SNAP_DOMAIN_CAP bytes) and point
 * ptrs at it. Refreshes a stale snapshot first. A set that overflowed is as good as none: the gate
 * then fails closed. */
static size_t gate_domains(char *blob, const char **ptrs)
{
    size_t n = 0;
    if (!snap_lock()) {
        return 0;
    }
    snap_ensure_locked();
    if (!s_snap.domains_overflow) {
        const char *src[GATE_DOMAINS];
        const size_t k = ma_ha_snapshot_domains(&s_snap, src, GATE_DOMAINS);
        for (; n < k; n++) {
            memcpy(blob + n * MA_HA_SNAP_DOMAIN_CAP, src[n], MA_HA_SNAP_DOMAIN_CAP);
            ptrs[n] = blob + n * MA_HA_SNAP_DOMAIN_CAP;
        }
    }
    snap_unlock();
    return n;
}

esp_err_t ma_ha_tools_snapshot_copy(char *out, size_t cap)
{
    if (out == NULL || cap < 64) {
        return ESP_ERR_INVALID_ARG;
    }
    out[0] = '\0';
    if (!snap_lock()) {
        return ESP_ERR_TIMEOUT;
    }
    snap_ensure_locked();
    esp_err_t ret = ESP_ERR_NOT_FOUND;
    if (s_snap_ok_valid && now64() - s_snap_ok_ms <= SNAP_TTL_MS && s_snap.total > 0) {
        if (ma_ha_snapshot_format(&s_snap, out, cap < SNAP_OUT_MAX ? cap : SNAP_OUT_MAX) > 0) {
            ret = ESP_OK;
        }
    }
    snap_unlock();
    return ret;
}

static esp_err_t call_execute(const char *input_json, const claw_cap_call_context_t *ctx, char *output,
                              size_t output_size)
{
    const unsigned stack_pre = (unsigned)uxTaskGetStackHighWaterMark(NULL);
    const uint32_t t0 = now_ms();
    const uint32_t request_id = ctx != NULL ? ctx->request_id : 0;
    esp_err_t ret = ESP_FAIL;
    ma_ha_gate_verdict_t verdict = MA_HA_GATE_BAD_ARGS;
    ma_ha_line_t line;
    memset(&line, 0, sizeof(line));
    bool have_line = false;
    const char *vlabel = NULL;   /* overrides the verdict in the log line for a failed exchange */
    size_t out_len = 0;
    char *args_json = NULL;
    char *out_args = NULL;
    char *dom_blob = NULL;
    char *body = NULL;
    cJSON *in = NULL;
    cJSON *answer = NULL;
    char name[NAME_CAP];
    name[0] = '\0';

    begin_request(request_id);

    /* The model's input: {"name": string, "arguments": object}. What the gate checks is the
     * re-serialised arguments, and that same string is what the gate rewrites and HA receives. */
    in = cJSON_Parse(input_json != NULL ? input_json : "");
    const cJSON *jn = cJSON_GetObjectItemCaseSensitive(in, "name");
    const cJSON *ja = cJSON_GetObjectItemCaseSensitive(in, "arguments");
    bool name_too_long = false;
    if (cJSON_IsString(jn) && jn->valuestring != NULL) {
        name_too_long = strlen(jn->valuestring) >= NAME_CAP;
        strlcpy(name, jn->valuestring, sizeof(name));
    }
    if (!cJSON_IsObject(in) || name[0] == '\0' || (ja != NULL && !cJSON_IsObject(ja))) {
        out_len = put_output(output, output_size, "The call needs a tool name and an arguments object.");
        goto describe;
    }
    args_json = ja != NULL ? cJSON_PrintUnformatted(ja) : strdup("{}");
    if (args_json == NULL) {
        vlabel = "no_mem";
        out_len = put_output(output, output_size, fail_sentence(ESP_ERR_NO_MEM));
        verdict = MA_HA_GATE_OK;   /* a failed call: described as failed below */
        goto transport_failed;
    }
    if (strlen(args_json) > ARGS_MAX) {
        out_len = put_output(output, output_size, "The arguments are too long for this tool.");
        goto describe;
    }
    if (name_too_long) {
        verdict = MA_HA_GATE_NOT_LISTED;
        out_len = put_output(output, output_size, "That tool is not available. Use ha_list_tools to see what is.");
        goto describe;
    }

    {
        const esp_err_t lerr = ensure_list();
        if (lerr != ESP_OK) {
            vlabel = "list_failed";
            out_len = put_output(output, output_size, fail_sentence(lerr));
            verdict = MA_HA_GATE_OK;
            goto transport_failed;
        }
    }

    {
        ma_ha_cfg_view_t view;
        ma_ha_gate_flags_t flags = {0};
        const bool have_flags = ma_ha_cfg_get(&view) == ESP_OK;
        if (have_flags) {
            flags.allow_locks = view.allow_locks;
            flags.allow_alarm = view.allow_alarm;
            flags.allow_covers = view.allow_covers;
            flags.allow_scripts = view.allow_scripts;
        }
        const char *domains[GATE_DOMAINS];
        dom_blob = calloc(GATE_DOMAINS, MA_HA_SNAP_DOMAIN_CAP);
        const size_t n_domains = dom_blob != NULL ? gate_domains(dom_blob, domains) : 0;
        const size_t out_cap = strlen(args_json) + ARGS_SLACK;
        out_args = calloc(1, out_cap);
        if (out_args == NULL) {
            vlabel = "no_mem";
            out_len = put_output(output, output_size, fail_sentence(ESP_ERR_NO_MEM));
            verdict = MA_HA_GATE_OK;
            goto transport_failed;
        }
        char blocked[40];
        blocked[0] = '\0';
        verdict = ma_ha_gate_check(name, args_json, s_req.table, s_req.n, domains, n_domains,
                                   have_flags ? &flags : NULL, out_args, out_cap, blocked, sizeof(blocked));
        if (verdict != MA_HA_GATE_OK && verdict != MA_HA_GATE_READ) {
            char sentence[96];
            switch (verdict) {
            case MA_HA_GATE_BLOCKED:
                blocked_sentence(blocked, sentence, sizeof(sentence));
                break;
            case MA_HA_GATE_NOT_LISTED:
                snprintf(sentence, sizeof(sentence), "That tool is not available. Use ha_list_tools to see what is.");
                break;
            case MA_HA_GATE_NO_SNAPSHOT:
                snprintf(sentence, sizeof(sentence),
                         "Blocked: the device could not read which Home Assistant entities are exposed.");
                break;
            default:
                snprintf(sentence, sizeof(sentence), "The arguments are not valid for this tool.");
                break;
            }
            out_len = put_output(output, output_size, sentence);
            goto describe;
        }
    }

    /* The gate approved: only now does anything go to Home Assistant, and only out_args. */
    {
        esp_err_t err = ma_ha_mcp_open();
        size_t blen = 0;
        if (err == ESP_OK) {
            err = ma_ha_mcp_call(name, out_args, &body, &blen);
        }
        if (err != ESP_OK) {
            vlabel = "call_failed";
            out_len = put_output(output, output_size, fail_sentence(err));
            goto transport_failed;
        }
        answer = cJSON_Parse(body);
        bool is_error = false;
        bool rpc_error = false;
        const char *text = answer != NULL ? result_text(answer, &is_error, &rpc_error) : NULL;
        if (answer == NULL || rpc_error) {
            vlabel = "rpc_error";
            out_len = put_output(output, output_size, "Home Assistant rejected the call.");
            goto transport_failed;
        }
        out_len = put_output(output, output_size, text != NULL ? text : "");
        if (is_error) {
            /* HA's own error text goes to the model; the face shows a failed line. */
            (void)ma_ha_line_describe(name, out_args, MA_HA_GATE_OK, true, body, &line);
            have_line = true;
            ret = ESP_FAIL;
            goto done;
        }
        if (verdict == MA_HA_GATE_READ) {
            have_line = text != NULL && strstr(name, "GetLiveContext") != NULL &&
                        ma_ha_snapshot_read_line(out_args, text, &line);
            if (!have_line) {
                /* another read tool: its intent part names the line */
                line.kind = MA_HA_LINE_READ;
                have_line = true;
                const char *sep = strstr(name, "__");
                strlcpy(line.name, sep != NULL ? sep + 2 : name, sizeof(line.name));
                strlcpy(line.outcome, "done", sizeof(line.outcome));
            }
        } else {
            have_line = ma_ha_line_describe(name, out_args, MA_HA_GATE_OK, true, body, &line);
        }
        ret = ESP_OK;
        goto done;
    }

transport_failed:
    (void)ma_ha_line_describe(name, args_json != NULL ? args_json : "{}", MA_HA_GATE_OK, false, NULL, &line);
    have_line = true;
    ret = ESP_FAIL;
    goto done;

describe:
    have_line = ma_ha_line_describe(name, args_json != NULL ? args_json : "{}", verdict, true, NULL, &line);
    ret = ESP_FAIL;

done:
    if (have_line) {
        emit(request_id, &line);
    }
    log_call(vlabel != NULL ? vlabel : verdict_name(verdict), ma_ha_mcp_last_status(), now_ms() - t0, out_len, stack_pre);
    cJSON_Delete(answer);
    cJSON_Delete(in);
    free(body);
    free(out_args);
    free(dom_blob);
    free(args_json);
    return ret;
}

/* ---- the group -------------------------------------------------------------------------- */

static const claw_cap_descriptor_t s_descriptors[] = {
    {
        .id = "ha_list_tools",
        .name = "ha_list_tools",
        .family = "home_assistant",
        .description = "List the Home Assistant tools this device may call: each tool's exact name, a short "
                       "description and its argument names. Call it when unsure of a tool name.",
        .kind = CLAW_CAP_KIND_CALLABLE,
        .cap_flags = CLAW_CAP_FLAG_CALLABLE_BY_LLM,
        .input_schema_json = "{\"type\":\"object\",\"properties\":{}}",
        .execute = list_execute,
    },
    {
        .id = "ha_call_tool",
        .name = "ha_call_tool",
        .family = "home_assistant",
        .description = "Call one Home Assistant tool by its exact name with an arguments object, to read or "
                       "control the home. Some actions (locks, alarm panels, covers, scripts) are refused "
                       "when the device settings do not allow them; the answer then says so.",
        .kind = CLAW_CAP_KIND_CALLABLE,
        .cap_flags = CLAW_CAP_FLAG_CALLABLE_BY_LLM,
        .input_schema_json = "{\"type\":\"object\",\"properties\":{\"name\":{\"type\":\"string\","
                             "\"description\":\"Exact tool name from ha_list_tools.\"},\"arguments\":"
                             "{\"type\":\"object\",\"description\":\"Arguments for that tool.\"}},"
                             "\"required\":[\"name\"]}",
        .execute = call_execute,
    },
};

static const claw_cap_group_t s_group = {
    .group_id = MA_HA_TOOLS_GROUP_ID,
    .descriptors = s_descriptors,
    .descriptor_count = sizeof(s_descriptors) / sizeof(s_descriptors[0]),
};

esp_err_t ma_ha_tools_app_register(const app_claw_config_t *config, const app_claw_storage_paths_t *paths)
{
    (void)config;
    (void)paths;
    return claw_cap_group_exists(s_group.group_id) ? ESP_OK : claw_cap_register_group(&s_group);
}

void ma_ha_tools_request_end(void)
{
    s_stale = true;
    ma_ha_mcp_close();
}
