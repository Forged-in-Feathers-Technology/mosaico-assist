/* See ma_ha_web.h. Logs carry codes and sizes only: never the token, a URL or a pipeline id. */
#include "ma_ha_web.h"

#include <stdlib.h>
#include <string.h>

#include "app_config.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "ma_ha_cfg.h"
#include "ma_ha_link.h"
#include "ma_ha_web_json.h"

static const char *TAG = "ma_ha_web";

/* Two urls, the pipeline and the agent id escaped to \uXXXX in the worst case, plus the fixed
 * keys (the new brain, switch and llm keys add well under 300 bytes). */
#define GET_BODY_CAP 4096
#define ERR_BODY_CAP 64
/* Ten keys, up to 16 pipelines and 8 agents of two 63-byte fields (escaped worst case does not
 * fit; the builder then leaves trailing entries out, agents first). */
#define TEST_BODY_CAP 8192

static esp_err_t send_json(httpd_req_t *req, const char *status, const char *body, size_t len)
{
    httpd_resp_set_status(req, status);
    httpd_resp_set_type(req, "application/json");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    return httpd_resp_send(req, body, (ssize_t)len);
}

static esp_err_t send_error(httpd_req_t *req, const char *status, const char *field)
{
    char body[ERR_BODY_CAP];
    int n = ma_ha_web_build_error(field, body, sizeof(body));
    if (n < 0) {
        return httpd_resp_send_500(req);
    }
    return send_json(req, status, body, (size_t)n);
}

/* CR-01: both POST routes take application/json only. A cross-origin page can send a "simple"
 * form or text/plain POST without a preflight; it cannot send this. */
static bool request_is_json(httpd_req_t *req)
{
    char ct[48];
    size_t len = httpd_req_get_hdr_value_len(req, "Content-Type");
    if (len == 0 || len >= sizeof(ct) ||
        httpd_req_get_hdr_value_str(req, "Content-Type", ct, sizeof(ct)) != ESP_OK) {
        return false;
    }
    return ma_ha_web_is_json_content_type(ct);
}

static esp_err_t send_unsupported_media_type(httpd_req_t *req)
{
    /* The unread body is dropped with the connection. */
    httpd_resp_set_hdr(req, "Connection", "close");
    const char body[] = "{\"error\":\"unsupported_media_type\"}";
    return send_json(req, "415 Unsupported Media Type", body, sizeof(body) - 1);
}

/* WR-01: a client that announces a body and then stalls must not pin an httpd worker. Each
 * httpd_req_recv waits up to the server's recv_wait_timeout; give up after this many in a row. */
#define RECV_TIMEOUTS_MAX 3

typedef enum { BODY_OK, BODY_TIMEOUT, BODY_ERROR } body_rc_t;

/* Read exactly total bytes into body. A recv that makes progress resets the timeout count. */
static body_rc_t read_body(httpd_req_t *req, char *body, size_t total)
{
    size_t got = 0;
    int timeouts = 0;
    while (got < total) {
        int r = httpd_req_recv(req, body + got, total - got);
        if (r == HTTPD_SOCK_ERR_TIMEOUT) {
            if (++timeouts >= RECV_TIMEOUTS_MAX) {
                return BODY_TIMEOUT;
            }
            continue;
        }
        if (r <= 0) {
            return BODY_ERROR;
        }
        timeouts = 0;
        got += (size_t)r;
    }
    return BODY_OK;
}

static esp_err_t send_request_timeout(httpd_req_t *req)
{
    httpd_resp_set_hdr(req, "Connection", "close");
    return httpd_resp_send_err(req, HTTPD_408_REQ_TIMEOUT, NULL);
}

/* Whether the on-device agent has an LLM key and which provider it uses, for the page banners
 * (D-10, D-11). The key itself is never copied out: app_config_t is loaded into PSRAM, two facts
 * are read, and the whole struct (it also holds the LLM key and the Wi-Fi password) is zeroed
 * before it is freed (T-03-09). A failed load reports no key and no provider. */
static void read_llm(ma_ha_web_llm_t *llm)
{
    memset(llm, 0, sizeof(*llm));
    app_config_t *cfg = heap_caps_calloc(1, sizeof(*cfg), MALLOC_CAP_SPIRAM);
    if (cfg == NULL) {
        cfg = heap_caps_calloc(1, sizeof(*cfg), MALLOC_CAP_INTERNAL);
    }
    if (cfg == NULL) {
        ESP_LOGW(TAG, "llm status: out of memory");
        return;
    }
    const esp_err_t err = app_config_load(cfg);
    if (err == ESP_OK) {
        llm->llm_key_set = cfg->llm_api_key[0] != '\0';
        const char *p = cfg->llm_endpoint_provider;
        size_t n = strnlen(p, sizeof(cfg->llm_endpoint_provider));
        bool ok = n > 0 && n < sizeof(llm->llm_provider);
        for (size_t i = 0; ok && i < n; i++) {
            const char c = p[i];
            ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
                 c == '_';
        }
        if (ok) {
            memcpy(llm->llm_provider, p, n);
        }
    } else {
        ESP_LOGW(TAG, "llm status: load failed: %s", esp_err_to_name(err));
    }
    memset(cfg, 0, sizeof(*cfg));
    heap_caps_free(cfg);
}

/* Set once at boot (ma_ha_web_set_status_provider); read by each GET. */
static void (*s_status_fn)(ma_ha_web_status_t *out, void *ctx);
static void *s_status_ctx;

void ma_ha_web_set_status_provider(void (*fn)(ma_ha_web_status_t *out, void *ctx), void *ctx)
{
    s_status_ctx = ctx;
    s_status_fn = fn;
}

static esp_err_t ha_get_handler(httpd_req_t *req)
{
    ma_ha_cfg_view_t *view = calloc(1, sizeof(*view));
    char *body = malloc(GET_BODY_CAP);
    if (view == NULL || body == NULL) {
        free(view);
        free(body);
        return httpd_resp_send_500(req);
    }
    esp_err_t err = ma_ha_cfg_get(view);
    ma_ha_web_llm_t llm;
    read_llm(&llm);
    ma_ha_web_status_t status;
    memset(&status, 0, sizeof(status));
    void (*status_fn)(ma_ha_web_status_t *, void *) = s_status_fn;
    if (status_fn != NULL) {
        status_fn(&status, s_status_ctx);
    }
    int n = (err == ESP_OK)
        ? ma_ha_web_build_get(view, &llm, status_fn != NULL ? &status : NULL, body, GET_BODY_CAP) : -1;
    esp_err_t rc;
    if (n < 0) {
        ESP_LOGW(TAG, "get failed: %s", esp_err_to_name(err));
        rc = httpd_resp_send_500(req);
    } else {
        rc = send_json(req, "200 OK", body, (size_t)n);
    }
    free(view);
    free(body);
    return rc;
}

static esp_err_t ha_post_handler(httpd_req_t *req)
{
    if (!request_is_json(req)) {
        return send_unsupported_media_type(req);
    }
    size_t total = req->content_len;
    if (total > MA_HA_WEB_BODY_MAX) {
        /* Checked before any byte is read; the unread body is dropped with the connection. */
        httpd_resp_set_hdr(req, "Connection", "close");
        return send_json(req, "413 Content Too Large", "{\"error\":\"too_large\"}", 21);
    }
    if (total == 0) {
        return send_error(req, "400 Bad Request", NULL);
    }
    char *body = malloc(total + 1);
    ma_ha_cfg_update_t *upd = calloc(1, sizeof(*upd));
    if (body == NULL || upd == NULL) {
        free(body);
        free(upd);
        return httpd_resp_send_500(req);
    }
    body_rc_t brc = read_body(req, body, total);
    if (brc != BODY_OK) {
        memset(body, 0, total);   /* a partial body may hold the start of the token */
        free(body);
        free(upd);
        return brc == BODY_TIMEOUT ? send_request_timeout(req) : ESP_FAIL;
    }
    body[total] = '\0';

    const char *bad = NULL;
    int prc = ma_ha_web_parse_post(body, total, upd, &bad);
    /* Scrub the request body: it may hold the token. */
    memset(body, 0, total + 1);
    free(body);
    if (prc != 0) {
        free(upd);
        return send_error(req, "400 Bad Request", prc == MA_HA_WEB_ERR_FIELD ? bad : NULL);
    }
    /* D-18: the off time is checked against the stored dim time when the POST does not carry one. */
    ma_ha_cfg_view_t *cur = calloc(1, sizeof(*cur));
    if (cur == NULL) {
        free(upd);
        return httpd_resp_send_500(req);
    }
    esp_err_t gerr = ma_ha_cfg_get(cur);
    const char *cross = gerr == ESP_OK ? ma_ha_web_check_update(cur, upd) : NULL;
    free(cur);
    if (gerr != ESP_OK) {
        free(upd);
        return httpd_resp_send_500(req);
    }
    if (cross != NULL) {
        free(upd);
        return send_error(req, "400 Bad Request", cross);
    }
    esp_err_t err = ma_ha_cfg_save(upd);
    memset(upd, 0, sizeof(*upd));
    free(upd);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "save failed: %s", esp_err_to_name(err));
        return httpd_resp_send_500(req);
    }
    return send_json(req, "200 OK", "{\"ok\":true}", 11);
}

/* ---- /api/ha/test ---------------------------------------------------------------------- */

/* POST: start one Test connection. 202 started, 400 url_invalid / no_token / token_invalid /
 * invalid_json, 409 busy (a test is running; nothing starts), 413 too_large, 415 when the body is
 * not application/json. The pasted token is used for this test only and never stored (a test
 * never writes NVS). With no token the stored one is used only when the url names the origin of
 * one of the two saved addresses; any other url answers no_token (CR-01). */
static esp_err_t ha_test_post_handler(httpd_req_t *req)
{
    if (!request_is_json(req)) {
        return send_unsupported_media_type(req);
    }
    size_t total = req->content_len;
    if (total > MA_HA_WEB_BODY_MAX) {
        httpd_resp_set_hdr(req, "Connection", "close");
        return send_json(req, "413 Content Too Large", "{\"error\":\"too_large\"}", 21);
    }
    if (total == 0) {
        return send_error(req, "400 Bad Request", NULL);
    }
    char *body = malloc(total + 1);
    char *url = calloc(1, MA_HA_CFG_URL_CAP);
    char *token = calloc(1, MA_HA_CFG_TOKEN_CAP);
    if (body == NULL || url == NULL || token == NULL) {
        free(body);
        free(url);
        free(token);
        return httpd_resp_send_500(req);
    }
    esp_err_t rc = ESP_FAIL;
    body_rc_t brc = read_body(req, body, total);
    if (brc != BODY_OK) {
        memset(body, 0, total);
        if (brc == BODY_TIMEOUT) {
            rc = send_request_timeout(req);
        }
        goto out;
    }
    body[total] = '\0';

    const char *bad = NULL;
    int prc = ma_ha_web_parse_test_post(body, total, url, MA_HA_CFG_URL_CAP, token,
                                        MA_HA_CFG_TOKEN_CAP, &bad);
    memset(body, 0, total + 1);   /* the body may hold the token */
    if (prc != 0) {
        rc = send_error(req, "400 Bad Request", prc == MA_HA_WEB_ERR_FIELD ? bad : NULL);
        goto out;
    }
    esp_err_t err = ma_ha_link_test_start(url, token);
    switch (err) {
    case ESP_OK:
        rc = send_json(req, "202 Accepted", "{\"ok\":true}", 11);
        break;
    case ESP_ERR_INVALID_STATE:
        rc = send_json(req, "409 Conflict", "{\"error\":\"busy\"}", 16);
        break;
    case ESP_ERR_INVALID_ARG:
        rc = send_error(req, "400 Bad Request", "url");
        break;
    case ESP_ERR_NOT_FOUND:
        rc = send_json(req, "400 Bad Request", "{\"error\":\"no_token\"}", 20);
        break;
    default:
        ESP_LOGW(TAG, "test start failed: %s", esp_err_to_name(err));
        rc = httpd_resp_send_500(req);
        break;
    }
out:
    memset(token, 0, MA_HA_CFG_TOKEN_CAP);
    free(body);
    free(url);
    free(token);
    return rc;
}

/* GET: the state and, once done, the result. Carries no token, URL or host. */
static esp_err_t ha_test_get_handler(httpd_req_t *req)
{
    ma_ha_test_result_t *res = calloc(1, sizeof(*res));
    char *body = malloc(TEST_BODY_CAP);
    if (res == NULL || body == NULL) {
        free(res);
        free(body);
        return httpd_resp_send_500(req);
    }
    (void)ma_ha_link_test_result(res);
    int n = ma_ha_web_build_test_result(res, body, TEST_BODY_CAP);
    esp_err_t rc = (n < 0) ? httpd_resp_send_500(req) : send_json(req, "200 OK", body, (size_t)n);
    free(res);
    free(body);
    return rc;
}

esp_err_t ma_ha_web_register(httpd_handle_t server)
{
    esp_err_t err = ma_ha_cfg_init();
    if (err != ESP_OK) {
        return err;
    }
    const httpd_uri_t handlers[] = {
        { .uri = "/api/ha", .method = HTTP_GET,  .handler = ha_get_handler,  .user_ctx = NULL },
        { .uri = "/api/ha", .method = HTTP_POST, .handler = ha_post_handler, .user_ctx = NULL },
        { .uri = "/api/ha/test", .method = HTTP_POST, .handler = ha_test_post_handler, .user_ctx = NULL },
        { .uri = "/api/ha/test", .method = HTTP_GET,  .handler = ha_test_get_handler,  .user_ctx = NULL },
    };
    for (size_t i = 0; i < sizeof(handlers) / sizeof(handlers[0]); ++i) {
        err = httpd_register_uri_handler(server, &handlers[i]);
        if (err != ESP_OK) {
            return err;
        }
    }
    return ESP_OK;
}
