/* ma_ha_mcp_client: see the header. The only capability-side reader of the stored HA token. */
#include "ma_ha_mcp_client.h"

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cJSON.h"
#include "esp_crt_bundle.h"
#include "esp_heap_caps.h"
#include "esp_http_client.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "ma_ha_cfg.h"
#include "ma_ha_proto.h"

#define ENDPOINT_PATH   "/api/mcp/assist"
#define HTTP_TIMEOUT_MS 8000
#define LOCK_WAIT_MS    20000
#define INIT_CAP        (4 * 1024)
#define LIST_CAP        (32 * 1024)
#define CALL_CAP        (16 * 1024)
#define LIVE_CAP        (64 * 1024)   /* GetLiveContext of a home with a few hundred entities */
#define NOTIFY_CAP      256
#define TOOL_NAME_MAX   96
#define ENDPOINT_CAP    (MA_HA_CFG_URL_CAP + 24)

typedef struct {
    char *buf;
    size_t cap;   /* bytes the buffer can hold, without the NUL */
    size_t len;
    bool truncated;
} rx_t;

static esp_http_client_handle_t s_client;
static rx_t s_rx;
static int s_next_id;
static int s_last_status;
static SemaphoreHandle_t s_mu;
static StaticSemaphore_t s_mu_storage;
static portMUX_TYPE s_mu_init = portMUX_INITIALIZER_UNLOCKED;

/* A write the compiler may not drop: scrubs a secret buffer. */
static void scrub(void *p, size_t n)
{
    volatile unsigned char *v = (volatile unsigned char *)p;
    while (n-- > 0) {
        *v++ = 0;
    }
}

static bool lock(void)
{
    if (s_mu == NULL) {
        portENTER_CRITICAL(&s_mu_init);
        if (s_mu == NULL) {
            s_mu = xSemaphoreCreateMutexStatic(&s_mu_storage);
        }
        portEXIT_CRITICAL(&s_mu_init);
    }
    return s_mu != NULL && xSemaphoreTake(s_mu, pdMS_TO_TICKS(LOCK_WAIT_MS)) == pdTRUE;
}

static void unlock(void)
{
    xSemaphoreGive(s_mu);
}

static void *alloc_big(size_t n)
{
    void *p = heap_caps_calloc(1, n, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    return p != NULL ? p : calloc(1, n);
}

static esp_err_t on_event(esp_http_client_event_t *evt)
{
    if (evt->event_id == HTTP_EVENT_ON_DATA && evt->data != NULL && evt->data_len > 0 &&
        s_rx.buf != NULL) {
        const size_t room = s_rx.cap - s_rx.len;
        size_t take = (size_t)evt->data_len;
        if (take > room) {
            take = room;
            s_rx.truncated = true;
        }
        memcpy(s_rx.buf + s_rx.len, evt->data, take);
        s_rx.len += take;
        s_rx.buf[s_rx.len] = '\0';
    }
    return ESP_OK;
}

static void drop_client_locked(void)
{
    if (s_client != NULL) {
        esp_http_client_cleanup(s_client);
        s_client = NULL;
    }
}

static esp_err_t status_to_err(int status)
{
    if (status >= 200 && status < 300) {
        return ESP_OK;
    }
    switch (status) {
    case 401: return MA_HA_MCP_ERR_UNAUTHORIZED;
    case 403: return MA_HA_MCP_ERR_FORBIDDEN;
    case 404: return MA_HA_MCP_ERR_NOT_FOUND;
    default: return MA_HA_MCP_ERR_HTTP;
    }
}

/* POST one JSON-RPC message with the lock held. On ESP_OK the body is in s_rx (owned by the
 * caller, which moves it out or frees it with rx_release). Never logs the body. */
static esp_err_t post_locked(const char *body, size_t rx_cap, int *status_out)
{
    if (s_client == NULL) {
        return MA_HA_MCP_ERR_NOT_OPEN;
    }
    s_rx.buf = alloc_big(rx_cap + 1);
    if (s_rx.buf == NULL) {
        return ESP_ERR_NO_MEM;
    }
    s_rx.cap = rx_cap;
    s_rx.len = 0;
    s_rx.truncated = false;

    esp_http_client_set_post_field(s_client, body, (int)strlen(body));
    const esp_err_t err = esp_http_client_perform(s_client);
    int status = 0;
    if (err == ESP_OK) {
        status = esp_http_client_get_status_code(s_client);
    }
    s_last_status = status;
    if (status_out != NULL) {
        *status_out = status;
    }
    if (err != ESP_OK) {
        free(s_rx.buf);
        memset(&s_rx, 0, sizeof(s_rx));
        /* A failed keep-alive connection is not reusable: the next open starts clean. */
        drop_client_locked();
        return err == ESP_ERR_HTTP_EAGAIN || err == ESP_ERR_TIMEOUT ? MA_HA_MCP_ERR_TIMEOUT
                                                                     : MA_HA_MCP_ERR_TRANSPORT;
    }
    const esp_err_t mapped = status_to_err(status);
    if (mapped != ESP_OK) {
        free(s_rx.buf);
        memset(&s_rx, 0, sizeof(s_rx));
        return mapped;
    }
    if (s_rx.truncated) {
        free(s_rx.buf);
        memset(&s_rx, 0, sizeof(s_rx));
        return MA_HA_MCP_ERR_TOO_BIG;
    }
    return ESP_OK;
}

static void rx_release(void)
{
    free(s_rx.buf);
    memset(&s_rx, 0, sizeof(s_rx));
}

/* A JSON-RPC answer with a result member and no error member. */
static bool body_is_result(const char *body)
{
    cJSON *root = cJSON_Parse(body);
    if (root == NULL) {
        return false;
    }
    const bool ok = cJSON_IsObject(cJSON_GetObjectItemCaseSensitive(root, "result")) &&
                    cJSON_GetObjectItemCaseSensitive(root, "error") == NULL;
    cJSON_Delete(root);
    return ok;
}

/* Build "<base>/api/mcp/assist" from the active address. False when there is none. */
static bool build_endpoint(char *out, size_t cap)
{
    ma_ha_cfg_view_t v;
    ma_ha_url_t parts;
    if (ma_ha_cfg_get(&v) != ESP_OK || !v.token_set || !ma_ha_url_validate(ma_ha_cfg_active_url(&v), &parts)) {
        return false;
    }
    const char *base = ma_ha_cfg_active_url(&v);
    size_t n = strlen(base);
    while (n > 0 && base[n - 1] == '/') {
        n--;
    }
    if (n + sizeof(ENDPOINT_PATH) > cap) {
        return false;
    }
    memcpy(out, base, n);
    memcpy(out + n, ENDPOINT_PATH, sizeof(ENDPOINT_PATH));
    return true;
}

static esp_err_t open_locked(void)
{
    if (s_client != NULL) {
        return ESP_OK;
    }
    char endpoint[ENDPOINT_CAP];
    if (!build_endpoint(endpoint, sizeof(endpoint))) {
        return MA_HA_MCP_ERR_NO_CONFIG;
    }
    esp_http_client_config_t hc = {
        .url = endpoint,
        .method = HTTP_METHOD_POST,
        .timeout_ms = HTTP_TIMEOUT_MS,
        .keep_alive_enable = true,
        .disable_auto_redirect = true, /* never follow a redirect to another host with the credential */
        .event_handler = on_event,
        .crt_bundle_attach = esp_crt_bundle_attach,
    };
    s_client = esp_http_client_init(&hc);
    scrub(endpoint, sizeof(endpoint));
    if (s_client == NULL) {
        return ESP_ERR_NO_MEM;
    }

    /* The credential lives in these two stack buffers only until the header is set. */
    char secret[MA_HA_CFG_TOKEN_CAP];
    char header[MA_HA_CFG_TOKEN_CAP + 8];
    esp_err_t err = ma_ha_cfg_copy_token(secret, sizeof(secret));
    if (err == ESP_OK) {
        const int n = snprintf(header, sizeof(header), "Bearer %s", secret);
        if (n > 0 && (size_t)n < sizeof(header)) {
            err = esp_http_client_set_header(s_client, "Authorization", header);
        } else {
            err = MA_HA_MCP_ERR_NO_CONFIG;
        }
    } else {
        err = MA_HA_MCP_ERR_NO_CONFIG;
    }
    scrub(secret, sizeof(secret));
    scrub(header, sizeof(header));
    if (err != ESP_OK) {
        drop_client_locked();
        return err;
    }
    esp_http_client_set_header(s_client, "Content-Type", "application/json");
    esp_http_client_set_header(s_client, "Accept", "application/json, text/event-stream");

    int status = 0;
    err = post_locked("{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"initialize\",\"params\":{\"protocolVersion\":"
                      "\"2025-11-25\",\"capabilities\":{},\"clientInfo\":{\"name\":\"mosaico-assist\","
                      "\"version\":\"0\"}}}",
                      INIT_CAP, &status);
    if (err == ESP_OK) {
        /* serverInfo.version may be empty: only the shape of the answer is checked. */
        const bool good = status == 200 && body_is_result(s_rx.buf);
        rx_release();
        err = good ? ESP_OK : MA_HA_MCP_ERR_PROTOCOL;
    }
    if (err == ESP_OK) {
        err = post_locked("{\"jsonrpc\":\"2.0\",\"method\":\"notifications/initialized\"}", NOTIFY_CAP, &status);
        if (err == ESP_OK) {
            rx_release();
            if (status != 200 && status != 202) {
                err = MA_HA_MCP_ERR_PROTOCOL;
            }
        }
    }
    if (err != ESP_OK) {
        drop_client_locked();
        return err;
    }
    s_next_id = 2;
    return ESP_OK;
}

esp_err_t ma_ha_mcp_open(void)
{
    if (!lock()) {
        return ESP_ERR_TIMEOUT;
    }
    const esp_err_t err = open_locked();
    unlock();
    return err;
}

/* Send body and hand the answer to the caller. */
static esp_err_t exchange(const char *body, size_t cap, char **out, size_t *len)
{
    if (out == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    *out = NULL;
    if (len != NULL) {
        *len = 0;
    }
    if (!lock()) {
        return ESP_ERR_TIMEOUT;
    }
    int status = 0;
    esp_err_t err = post_locked(body, cap, &status);
    if (err == ESP_OK) {
        if (status != 200) {
            rx_release();
            err = MA_HA_MCP_ERR_PROTOCOL;
        } else {
            *out = s_rx.buf;
            if (len != NULL) {
                *len = s_rx.len;
            }
            memset(&s_rx, 0, sizeof(s_rx));
        }
    }
    unlock();
    return err;
}

esp_err_t ma_ha_mcp_list(char **out, size_t *len)
{
    char body[96];
    if (!lock()) {
        return ESP_ERR_TIMEOUT;
    }
    const int id = s_next_id++;
    unlock();
    snprintf(body, sizeof(body), "{\"jsonrpc\":\"2.0\",\"id\":%d,\"method\":\"tools/list\"}", id);
    return exchange(body, LIST_CAP, out, len);
}

static bool tool_name_ok(const char *tool)
{
    const size_t n = tool != NULL ? strlen(tool) : 0;
    if (n == 0 || n >= TOOL_NAME_MAX) {
        return false;
    }
    for (size_t i = 0; i < n; i++) {
        const char c = tool[i];
        const bool plain = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
                           c == '_' || c == '-' || c == '.';
        if (!plain) {
            return false;
        }
    }
    return true;
}

esp_err_t ma_ha_mcp_call(const char *tool, const char *args_json, char **out, size_t *len)
{
    if (!tool_name_ok(tool) || args_json == NULL || args_json[0] != '{') {
        return ESP_ERR_INVALID_ARG;
    }
    const size_t n = strlen(tool) + strlen(args_json) + 128;
    char *body = alloc_big(n);
    if (body == NULL) {
        return ESP_ERR_NO_MEM;
    }
    if (!lock()) {
        free(body);
        return ESP_ERR_TIMEOUT;
    }
    const int id = s_next_id++;
    unlock();
    snprintf(body, n,
             "{\"jsonrpc\":\"2.0\",\"id\":%d,\"method\":\"tools/call\",\"params\":{\"name\":\"%s\","
             "\"arguments\":%s}}",
             id, tool, args_json);
    const size_t cap = strstr(tool, "GetLiveContext") != NULL ? LIVE_CAP : CALL_CAP;
    const esp_err_t err = exchange(body, cap, out, len);
    scrub(body, n);
    free(body);
    return err;
}

int ma_ha_mcp_last_status(void)
{
    return s_last_status;
}

void ma_ha_mcp_close(void)
{
    if (!lock()) {
        return;
    }
    drop_client_locked();
    unlock();
}
