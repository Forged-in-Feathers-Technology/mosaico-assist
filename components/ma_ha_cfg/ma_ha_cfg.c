/* See ma_ha_cfg.h. Logs carry codes and counts only: never the token, a URL or a pipeline id. */
#include "ma_ha_cfg.h"

#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "ma_ha_proto.h"
#include "nvs.h"

static const char *TAG = "ma_ha_cfg";

#define NS "ma_ha"
#define KEY_URL_OLD "url"   /* the single address before the two slots; migrated once */
#define KEY_URL_LOCAL "url_local"
#define KEY_URL_REMOTE "url_remote"
#define KEY_ACTIVE "active"
#define KEY_TOKEN "token"
#define KEY_PIPELINE "pipeline"
#define KEY_EOS "eos"
#define KEY_BRAIN "brain"
#define KEY_BRAIN_AGENT "brain_agent"
#define KEY_ALLOW_LOCKS "allow_locks"
#define KEY_ALLOW_ALARM "allow_alarm"
#define KEY_ALLOW_COVERS "allow_covers"
#define KEY_ALLOW_SCRIPTS "allow_scripts"
#define KEY_PRES_MODE "pres_mode"
#define KEY_PRES_CLEAR "pres_clear"
#define KEY_PRES_OCC "pres_occ"
#define KEY_PRES_CTL "pres_ctl"
#define KEY_PRES_PAUSE "pres_pause"
#define KEY_SCR_DIM "scr_dim"
#define KEY_SCR_OFF "scr_off"
#define KEY_SAT_ENTITY "sat_entity"

static SemaphoreHandle_t s_lock;
static void (*s_change_cb)(void *ctx);
static void *s_change_ctx;
/* Extra subscribers (plan 04-14): told after the link's callback on ANY applied change (connection,
 * presence, entities or screen times), because they re-read ma_ha_cfg_get themselves. */
static struct {
    void (*cb)(void *ctx);
    void *ctx;
} s_extra[MA_HA_CFG_EXTRA_CBS];
static bool s_stats_logged;

/* Used NVS entries of the default partition, or -1 when the stats are unavailable. */
static int nvs_used_entries(void)
{
    nvs_stats_t st;
    return nvs_get_stats(NULL, &st) == ESP_OK ? (int)st.used_entries : -1;
}

/* Read one string key into out; an absent key gives "" and ESP_OK. */
static esp_err_t read_str(nvs_handle_t h, const char *key, char *out, size_t cap);

/* Move a stored single "url" into url_local once, then erase it. Idempotent and crash safe: the
 * new key is written before the old one is erased, and a boot that finds both just erases the old
 * one. The active slot stays local (the default); the token is untouched. Called under s_lock. */
static void migrate_old_url(void)
{
    nvs_handle_t h;
    if (nvs_open(NS, NVS_READONLY, &h) != ESP_OK) {
        return;   /* no namespace yet: nothing to migrate */
    }
    size_t len = 0;
    const bool has_old = nvs_get_str(h, KEY_URL_OLD, NULL, &len) == ESP_OK;
    nvs_close(h);
    if (!has_old) {
        return;
    }
    esp_err_t err = nvs_open(NS, NVS_READWRITE, &h);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "url migration: open failed: %s", esp_err_to_name(err));
        return;
    }
    size_t ll = 0;
    if (nvs_get_str(h, KEY_URL_LOCAL, NULL, &ll) == ESP_ERR_NVS_NOT_FOUND) {
        char old[MA_HA_CFG_URL_CAP];
        err = read_str(h, KEY_URL_OLD, old, sizeof(old));
        if (err == ESP_OK) {
            err = nvs_set_str(h, KEY_URL_LOCAL, old);
        }
        memset(old, 0, sizeof(old));
    }
    if (err == ESP_OK) {
        err = nvs_erase_key(h, KEY_URL_OLD);
    }
    if (err == ESP_OK) {
        err = nvs_commit(h);
    }
    nvs_close(h);
    if (err == ESP_OK) {
        ESP_LOGI(TAG, "moved the saved address into the local slot");
    } else {
        ESP_LOGW(TAG, "url migration failed: %s", esp_err_to_name(err));
    }
}

esp_err_t ma_ha_cfg_init(void)
{
    if (s_lock != NULL) {
        return ESP_OK;
    }
    SemaphoreHandle_t lock = xSemaphoreCreateMutex();
    if (lock == NULL) {
        return ESP_ERR_NO_MEM;
    }
    xSemaphoreTake(lock, portMAX_DELAY);
    s_lock = lock;   /* readers that see it wait on the lock until the migration is done */
    migrate_old_url();
    xSemaphoreGive(lock);
    return ESP_OK;
}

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

/* A u8 switch: only a stored 1 is true; a missing key is false (D-13). */
static esp_err_t read_switch(nvs_handle_t h, const char *key, bool *out)
{
    uint8_t v = 0;
    esp_err_t err = nvs_get_u8(h, key, &v);
    if (err == ESP_ERR_NVS_NOT_FOUND) {
        *out = false;
        return ESP_OK;
    }
    *out = (err == ESP_OK) && v == 1;
    return err;
}

/* An all-zero view with the Phase 4 defaults filled in (what an empty store reads as). */
static void reset_view(ma_ha_cfg_view_t *out)
{
    memset(out, 0, sizeof(*out));
    ma_ha_cfg_view_defaults(out);
}

/* A string key whose absence means def (a stored "" is a deliberate empty and stays empty). */
static esp_err_t read_str_def(nvs_handle_t h, const char *key, char *out, size_t cap, const char *def)
{
    size_t len = cap;
    esp_err_t err = nvs_get_str(h, key, out, &len);
    if (err == ESP_ERR_NVS_NOT_FOUND) {
        snprintf(out, cap, "%s", def);
        return ESP_OK;
    }
    if (err != ESP_OK) {
        out[0] = '\0';
    }
    return err;
}

/* Read every field of an open namespace into *out (reset to the defaults first). */
static esp_err_t read_view(nvs_handle_t h, ma_ha_cfg_view_t *out)
{
    reset_view(out);
    esp_err_t err = read_str(h, KEY_URL_LOCAL, out->url_local, sizeof(out->url_local));
    if (err == ESP_OK) {
        err = read_str(h, KEY_URL_REMOTE, out->url_remote, sizeof(out->url_remote));
    }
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
    if (err == ESP_OK) {
        uint8_t act = 0;
        esp_err_t aerr = nvs_get_u8(h, KEY_ACTIVE, &act);
        if (aerr != ESP_OK && aerr != ESP_ERR_NVS_NOT_FOUND) {
            err = aerr;
        }
        out->active = (aerr == ESP_OK) ? ma_ha_slot_from_stored(act) : MA_HA_SLOT_LOCAL;
    }
    if (err == ESP_OK) {
        uint8_t brain = 0;
        esp_err_t berr = nvs_get_u8(h, KEY_BRAIN, &brain);
        if (berr != ESP_OK && berr != ESP_ERR_NVS_NOT_FOUND) {
            err = berr;
        }
        out->brain = (berr == ESP_OK) ? ma_ha_brain_from_stored(brain) : MA_HA_BRAIN_AUTO;
    }
    if (err == ESP_OK) {
        err = read_str(h, KEY_BRAIN_AGENT, out->brain_agent, sizeof(out->brain_agent));
    }
    if (err == ESP_OK) {
        err = read_switch(h, KEY_ALLOW_LOCKS, &out->allow_locks);
    }
    if (err == ESP_OK) {
        err = read_switch(h, KEY_ALLOW_ALARM, &out->allow_alarm);
    }
    if (err == ESP_OK) {
        err = read_switch(h, KEY_ALLOW_COVERS, &out->allow_covers);
    }
    if (err == ESP_OK) {
        err = read_switch(h, KEY_ALLOW_SCRIPTS, &out->allow_scripts);
    }
    if (err == ESP_OK) {
        /* D-19: a missing or out-of-range pres_mode is off. */
        uint8_t pm = 0;
        esp_err_t perr = nvs_get_u8(h, KEY_PRES_MODE, &pm);
        if (perr != ESP_OK && perr != ESP_ERR_NVS_NOT_FOUND) {
            err = perr;
        }
        out->presence_mode = (perr == ESP_OK) ? ma_ha_pres_mode_from_stored(pm) : MA_HA_PRES_MODE_OFF;
    }
    if (err == ESP_OK) {
        uint16_t clear_s = 0;
        esp_err_t cerr = nvs_get_u16(h, KEY_PRES_CLEAR, &clear_s);
        if (cerr != ESP_OK && cerr != ESP_ERR_NVS_NOT_FOUND) {
            err = cerr;
        }
        out->presence_clear_s = (cerr == ESP_OK) ? ma_ha_pres_clear_from_stored(clear_s)
                                                 : MA_HA_PRES_CLEAR_DEFAULT_S;
    }
    if (err == ESP_OK) {
        err = read_str_def(h, KEY_PRES_OCC, out->presence_occupied_entity,
                           sizeof(out->presence_occupied_entity), MA_HA_PRES_OCCUPIED_DEFAULT);
    }
    if (err == ESP_OK) {
        err = read_str_def(h, KEY_PRES_CTL, out->presence_control_entity,
                           sizeof(out->presence_control_entity), MA_HA_PRES_CONTROL_DEFAULT);
    }
    if (err == ESP_OK) {
        uint8_t pause = 0;
        esp_err_t qerr = nvs_get_u8(h, KEY_PRES_PAUSE, &pause);
        if (qerr != ESP_OK && qerr != ESP_ERR_NVS_NOT_FOUND) {
            err = qerr;
        }
        out->presence_pause = (qerr == ESP_OK) ? ma_ha_pres_pause_from_stored(pause)
                                               : MA_HA_PRES_PAUSE_STOP;
    }
    if (err == ESP_OK) {
        uint32_t dim = 0;
        esp_err_t derr = nvs_get_u32(h, KEY_SCR_DIM, &dim);
        if (derr != ESP_OK && derr != ESP_ERR_NVS_NOT_FOUND) {
            err = derr;
        }
        out->screen_dim_s = (derr == ESP_OK) ? ma_ha_screen_dim_from_stored(dim)
                                             : MA_HA_SCREEN_DIM_DEFAULT_S;
    }
    if (err == ESP_OK) {
        uint32_t off = 0;
        esp_err_t oerr = nvs_get_u32(h, KEY_SCR_OFF, &off);
        if (oerr != ESP_OK && oerr != ESP_ERR_NVS_NOT_FOUND) {
            err = oerr;
        }
        out->screen_off_s = (oerr == ESP_OK) ? ma_ha_screen_off_from_stored(off)
                                             : MA_HA_SCREEN_OFF_DEFAULT_S;
    }
    if (err == ESP_OK) {
        err = read_str(h, KEY_SAT_ENTITY, out->satellite_entity, sizeof(out->satellite_entity));
    }
    if (err != ESP_OK) {
        reset_view(out);
    }
    return err;
}

esp_err_t ma_ha_cfg_get(ma_ha_cfg_view_t *out)
{
    if (out == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    reset_view(out);
    if (s_lock == NULL) {
        return ESP_ERR_INVALID_STATE;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    nvs_handle_t h;
    esp_err_t err = nvs_open(NS, NVS_READONLY, &h);
    if (err == ESP_ERR_NVS_NOT_FOUND) {
        err = ESP_OK;   /* namespace not created yet: every field is at its default */
    } else if (err == ESP_OK) {
        err = read_view(h, out);
        nvs_close(h);
    }
    xSemaphoreGive(s_lock);
    if (err != ESP_OK) {
        reset_view(out);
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
    bool changed = false;   /* a connection field changed: only then is the link told (UI-SPEC) */
    bool any_changed = false;  /* any applied setting changed: the extra subscribers are told */
    esp_err_t err = nvs_open(NS, NVS_READWRITE, &h);
    if (err == ESP_OK) {
        /* The decision (including CR-01: a new origin without a new token drops the token, a
         * switch of the active slot never does) is ma_ha_cfg_core_apply's; this only persists it. */
        ma_ha_cfg_view_t *st = calloc(1, sizeof(*st));
        err = st != NULL ? read_view(h, st) : ESP_ERR_NO_MEM;
        if (err == ESP_OK) {
            const ma_ha_cfg_effect_t fx = ma_ha_cfg_core_apply(st, u);
            if (fx.erase_token) {
                err = nvs_erase_key(h, KEY_TOKEN);
                if (err == ESP_ERR_NVS_NOT_FOUND) {
                    err = ESP_OK;
                }
            }
            if (err == ESP_OK && u->has_url_local) {
                err = nvs_set_str(h, KEY_URL_LOCAL, u->url_local);
            }
            if (err == ESP_OK && u->has_url_remote) {
                err = nvs_set_str(h, KEY_URL_REMOTE, u->url_remote);
            }
            if (err == ESP_OK && u->has_active) {
                err = nvs_set_u8(h, KEY_ACTIVE, st->active == MA_HA_SLOT_REMOTE ? 1 : 0);
            }
            if (err == ESP_OK && fx.set_token) {
                err = nvs_set_str(h, KEY_TOKEN, u->token);
            }
            if (err == ESP_OK && u->has_pipeline) {
                err = nvs_set_str(h, KEY_PIPELINE, u->pipeline);
            }
            if (err == ESP_OK && u->has_eos) {
                err = nvs_set_u8(h, KEY_EOS, u->eos == MA_HA_EOS_QUICK ? 1 : 0);
            }
            if (err == ESP_OK && u->has_brain) {
                err = nvs_set_u8(h, KEY_BRAIN, (uint8_t)st->brain);
            }
            if (err == ESP_OK && u->has_brain_agent) {
                err = nvs_set_str(h, KEY_BRAIN_AGENT, u->brain_agent);
            }
            if (err == ESP_OK && u->has_allow_locks) {
                err = nvs_set_u8(h, KEY_ALLOW_LOCKS, st->allow_locks ? 1 : 0);
            }
            if (err == ESP_OK && u->has_allow_alarm) {
                err = nvs_set_u8(h, KEY_ALLOW_ALARM, st->allow_alarm ? 1 : 0);
            }
            if (err == ESP_OK && u->has_allow_covers) {
                err = nvs_set_u8(h, KEY_ALLOW_COVERS, st->allow_covers ? 1 : 0);
            }
            if (err == ESP_OK && u->has_allow_scripts) {
                err = nvs_set_u8(h, KEY_ALLOW_SCRIPTS, st->allow_scripts ? 1 : 0);
            }
            if (err == ESP_OK && u->has_presence_mode) {
                err = nvs_set_u8(h, KEY_PRES_MODE, (uint8_t)st->presence_mode);
            }
            if (err == ESP_OK && u->has_presence_clear_s) {
                err = nvs_set_u16(h, KEY_PRES_CLEAR, st->presence_clear_s);
            }
            if (err == ESP_OK && u->has_presence_occupied_entity) {
                err = nvs_set_str(h, KEY_PRES_OCC, st->presence_occupied_entity);
            }
            if (err == ESP_OK && u->has_presence_control_entity) {
                err = nvs_set_str(h, KEY_PRES_CTL, st->presence_control_entity);
            }
            if (err == ESP_OK && u->has_presence_pause) {
                err = nvs_set_u8(h, KEY_PRES_PAUSE, st->presence_pause == MA_HA_PRES_PAUSE_HOLD ? 1 : 0);
            }
            if (err == ESP_OK && u->has_screen_dim_s) {
                err = nvs_set_u32(h, KEY_SCR_DIM, (uint32_t)st->screen_dim_s);
            }
            if (err == ESP_OK && u->has_screen_off_s) {
                err = nvs_set_u32(h, KEY_SCR_OFF, (uint32_t)st->screen_off_s);
            }
            if (err == ESP_OK && u->has_satellite_entity) {
                err = nvs_set_str(h, KEY_SAT_ENTITY, st->satellite_entity);
            }
            changed = fx.connection_changed;
            any_changed = fx.connection_changed || fx.presence_changed || fx.entities_changed || fx.screen_changed;
        }
        free(st);
        if (err == ESP_OK) {
            err = nvs_commit(h);
        }
        nvs_close(h);
    }
    if (err == ESP_OK && log_stats) {
        s_stats_logged = true;
        ESP_LOGI(TAG, "first save: nvs used entries %d -> %d", used_before, nvs_used_entries());
    }
    void (*cb)(void *) = (err == ESP_OK && changed) ? s_change_cb : NULL;
    void *cb_ctx = s_change_ctx;
    struct {
        void (*cb)(void *ctx);
        void *ctx;
    } extra[MA_HA_CFG_EXTRA_CBS];
    memcpy(extra, s_extra, sizeof extra);
    xSemaphoreGive(s_lock);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "save failed: %s", esp_err_to_name(err));
        return err;
    }
    /* Once, after the commit, only for a connection change, outside the lock so the callback may call ma_ha_cfg_get. */
    if (cb != NULL) {
        cb(cb_ctx);
    }
    if (any_changed) {
        for (int i = 0; i < MA_HA_CFG_EXTRA_CBS; i++) {
            if (extra[i].cb != NULL) {
                extra[i].cb(extra[i].ctx);
            }
        }
    }
    return ESP_OK;
}

esp_err_t ma_ha_cfg_add_change_cb(void (*cb)(void *ctx), void *ctx)
{
    if (cb == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    if (s_lock != NULL) {
        xSemaphoreTake(s_lock, portMAX_DELAY);
    }
    esp_err_t err = ESP_ERR_NO_MEM;
    for (int i = 0; i < MA_HA_CFG_EXTRA_CBS; i++) {
        if (s_extra[i].cb == cb && s_extra[i].ctx == ctx) {
            err = ESP_OK;
            break;
        }
        if (s_extra[i].cb == NULL) {
            s_extra[i].cb = cb;
            s_extra[i].ctx = ctx;
            err = ESP_OK;
            break;
        }
    }
    if (s_lock != NULL) {
        xSemaphoreGive(s_lock);
    }
    return err;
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
