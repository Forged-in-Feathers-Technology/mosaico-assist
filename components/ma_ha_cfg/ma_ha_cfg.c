/* See ma_ha_cfg.h. Logs carry codes and counts only: never the token, a URL or a pipeline id. */
#include "ma_ha_cfg.h"

#include <string.h>

#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "nvs.h"

static const char *TAG = "ma_ha_cfg";

#define NS "ma_ha"
#define KEY_URL "url"
#define KEY_TOKEN "token"
#define KEY_PIPELINE "pipeline"
#define KEY_EOS "eos"

static SemaphoreHandle_t s_lock;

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
            out->eos = (eerr == ESP_OK && eos == 1) ? MA_HA_EOS_QUICK : MA_HA_EOS_DEFAULT;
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
    nvs_handle_t h;
    esp_err_t err = nvs_open(NS, NVS_READWRITE, &h);
    if (err == ESP_OK) {
        if (u->has_url) {
            err = nvs_set_str(h, KEY_URL, u->url);
        }
        if (err == ESP_OK && u->has_token && u->token[0] != '\0') {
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
    xSemaphoreGive(s_lock);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "save failed: %s", esp_err_to_name(err));
    }
    return err;
}

void ma_ha_cfg_set_change_cb(void (*cb)(void *ctx), void *ctx)
{
    (void)cb;
    (void)ctx;
}
