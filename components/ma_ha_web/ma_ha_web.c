/* See ma_ha_web.h. Logs carry codes and sizes only: never the token, a URL or a pipeline id. */
#include "ma_ha_web.h"

#include <stdlib.h>
#include <string.h>

#include "esp_log.h"
#include "ma_ha_cfg.h"
#include "ma_ha_web_json.h"

static const char *TAG = "ma_ha_web";

/* url and pipeline escaped to \uXXXX in the worst case, plus the fixed keys. */
#define GET_BODY_CAP 2048
#define ERR_BODY_CAP 64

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
    int n = (err == ESP_OK) ? ma_ha_web_build_get(view, body, GET_BODY_CAP) : -1;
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
    size_t got = 0;
    while (got < total) {
        int r = httpd_req_recv(req, body + got, total - got);
        if (r == HTTPD_SOCK_ERR_TIMEOUT) {
            continue;
        }
        if (r <= 0) {
            free(body);
            free(upd);
            return ESP_FAIL;
        }
        got += (size_t)r;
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
    esp_err_t err = ma_ha_cfg_save(upd);
    memset(upd, 0, sizeof(*upd));
    free(upd);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "save failed: %s", esp_err_to_name(err));
        return httpd_resp_send_500(req);
    }
    return send_json(req, "200 OK", "{\"ok\":true}", 11);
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
    };
    for (size_t i = 0; i < sizeof(handlers) / sizeof(handlers[0]); ++i) {
        err = httpd_register_uri_handler(server, &handlers[i]);
        if (err != ESP_OK) {
            return err;
        }
    }
    return ESP_OK;
}
