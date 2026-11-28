/* See ma_ha_cfg.h. Logs carry codes and counts only: never the token, a URL or a pipeline id. */
#include "ma_ha_cfg.h"

#include <stdbool.h>
#include <string.h>

#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "ma_ha_proto.h"
#include "nvs.h"

static const char *TAG = "ma_ha_cfg";

#define NS "ma_ha"
#define KEY_URL "url"
#define KEY_TOKEN "token"
#define KEY_PIPELINE "pipeline"
#define KEY_EOS "eos"

static SemaphoreHandle_t s_lock;
static void (*s_change_cb)(void *ctx);
static void *s_change_ctx;
static bool s_stats_logged;

/* Used NVS entries of the default partition, or -1 when the stats are unavailable. */
static int nvs_used_entries(void)
{
    nvs_stats_t st;
    return nvs_get_stats(NULL, &st) == ESP_OK ? (int)st.used_entries : -1;
}

esp_err_t ma_ha_cfg_init(void)
{
    if (s_lock != NULL) {
        return ESP_OK;
    }
    s_lock = xSemaphoreCreateMutex();
    return s_lock != NULL ? ESP_OK : ESP_ERR_NO_MEM;
}

/* Read one string key into out; an absent key gives "" and ESP_OK. */
static esp_err_t read_str(nvs_handle_t h, const char *key, char *out, size_t cap)
{
    size_t len = cap;
    esp_err_t err = nvs_get_str(h, key, out, &len);
    if (err == ESP_ERR_NVS_NOT_FOUND) {
        out[0] = '\0';
        return ESP_OK;
    }
    if (err != ESP_OK) {
        out[0] = '\0';
    }
    return err;
}

esp_err_t ma_ha_cfg_get(ma_ha_cfg_view_t *out)
{
    if (out == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    memset(out, 0, sizeof(*out));
    if (s_lock == NULL) {
        return ESP_ERR_INVALID_STATE;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    nvs_handle_t h;
    esp_err_t err = nvs_open(NS, NVS_READONLY, &h);
    if (err == ESP_ERR_NVS_NOT_FOUND) {
        err = ESP_OK;   /* namespace not created yet: every field is at its default */
    } else if (err == ESP_OK) {
        err = read_str(h, KEY_URL, out->url, sizeof(out->url));
        if (err == ESP_OK) {
            err = read_str(h, KEY_PIPELINE, out->pipeline, sizeof(out->pipeline));
        }
        if (err == ESP_OK) {
            size_t len = 0;
            esp_err_t terr = nvs_get_str(h, KEY_TOKEN, NULL, &len);
            out->token_set = (terr == ESP_OK && len > 1);
            if (terr != ESP_OK && terr != ESP_ERR_NVS_NOT_FOUND) {
                err = terr;
            }
        }
        if (err == ESP_OK) {
            uint8_t eos = 0;
            esp_err_t eerr = nvs_get_u8(h, KEY_EOS, &eos);
            if (eerr != ESP_OK && eerr != ESP_ERR_NVS_NOT_FOUND) {
                err = eerr;
            }
            out->eos = (eerr == ESP_OK) ? ma_ha_eos_from_stored(eos) : MA_HA_EOS_DEFAULT;
        }
        nvs_close(h);
    }
    xSemaphoreGive(s_lock);
    if (err != ESP_OK) {
        memset(out, 0, sizeof(*out));
        ESP_LOGW(TAG, "read failed: %s", esp_err_to_name(err));
    }
    return err;
}

esp_err_t ma_ha_cfg_copy_token(char *out, size_t cap)
{
    if (out == NULL || cap == 0 || s_lock == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    out[0] = '\0';
    xSemaphoreTake(s_lock, portMAX_DELAY);
    nvs_handle_t h;
    esp_err_t err = nvs_open(NS, NVS_READONLY, &h);
    if (err == ESP_ERR_NVS_NOT_FOUND) {
        err = ESP_ERR_NOT_FOUND;
    } else if (err == ESP_OK) {
        size_t len = cap;
        err = nvs_get_str(h, KEY_TOKEN, out, &len);
        if (err == ESP_ERR_NVS_NOT_FOUND) {
            err = ESP_ERR_NOT_FOUND;
        } else if (err == ESP_ERR_NVS_INVALID_LENGTH) {
            err = ESP_ERR_INVALID_SIZE;
        } else if (err == ESP_OK && len <= 1) {
            out[0] = '\0';
            err = ESP_ERR_NOT_FOUND;
        }
        nvs_close(h);
    }
    xSemaphoreGive(s_lock);
    if (err != ESP_OK) {
        out[0] = '\0';
    }
    return err;
}

esp_err_t ma_ha_cfg_save(const ma_ha_cfg_update_t *u)
{
    if (u == NULL || s_lock == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const bool log_stats = !s_stats_logged;
    const int used_before = log_stats ? nvs_used_entries() : 0;
    nvs_handle_t h;
    esp_err_t err = nvs_open(NS, NVS_READWRITE, &h);
    if (err == ESP_OK) {
        const bool new_token = u->has_token && u->token[0] != '\0';
        if (u->has_url) {
            /* CR-01: the stored token belongs to the stored origin. A save that names another
             * origin without a new token drops the token, so it can never follow the URL to a
             * host the user did not paste it for. The same origin (case, default port, trailing
             * slash aside) keeps it. */
            if (!new_token) {
                char old_url[MA_HA_CFG_URL_CAP];
                if (read_str(h, KEY_URL, old_url, sizeof(old_url)) != ESP_OK ||
                    !ma_ha_url_same(old_url, u->url)) {
                    err = nvs_erase_key(h, KEY_TOKEN);
                    if (err == ESP_ERR_NVS_NOT_FOUND) {
                        err = ESP_OK;
                    }
                }
            }
            if (err == ESP_OK) {
                err = nvs_set_str(h, KEY_URL, u->url);
            }
        }
        if (err == ESP_OK && new_token) {
            err = nvs_set_str(h, KEY_TOKEN, u->token);
        }
        if (err == ESP_OK && u->has_pipeline) {
            err = nvs_set_str(h, KEY_PIPELINE, u->pipeline);
        }
        if (err == ESP_OK && u->has_eos) {
            err = nvs_set_u8(h, KEY_EOS, u->eos == MA_HA_EOS_QUICK ? 1 : 0);
        }
        if (err == ESP_OK) {
            err = nvs_commit(h);
        }
        nvs_close(h);
    }
    if (err == ESP_OK && log_stats) {
        s_stats_logged = true;
        ESP_LOGI(TAG, "first save: nvs used entries %d -> %d", used_before, nvs_used_entries());
    }
    void (*cb)(void *) = (err == ESP_OK) ? s_change_cb : NULL;
    void *cb_ctx = s_change_ctx;
    xSemaphoreGive(s_lock);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "save failed: %s", esp_err_to_name(err));
        return err;
    }
    /* Once, after the commit, outside the lock so the callback may call ma_ha_cfg_get. */
    if (cb != NULL) {
        cb(cb_ctx);
    }
    return ESP_OK;
}

void ma_ha_cfg_set_change_cb(void (*cb)(void *ctx), void *ctx)
{
    if (s_lock == NULL) {
        s_change_cb = cb;
        s_change_ctx = ctx;
        return;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_change_cb = cb;
    s_change_ctx = ctx;
    xSemaphoreGive(s_lock);
}
