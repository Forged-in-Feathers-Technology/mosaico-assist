/*
 * ma_ha_cfg: the Home Assistant settings, stored in their own NVS namespace "ma_ha" (D-16), never
 * in app_config_t. Keys: url, token, pipeline (strings) and eos (u8, 0 default, 1 quick).
 *
 * The token is write-only for everything except ma_ha_link: ma_ha_cfg_get() reports token_set
 * only, and nothing in this component or in ma_ha_web logs or returns the token (CFG-01).
 *
 * Reads and saves are serialised by one mutex, so a reader never sees half a save.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>

#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

#define MA_HA_CFG_URL_CAP       201   /* base URL, with the terminating NUL (MA_HA_HOST_MAX) */
#define MA_HA_CFG_TOKEN_MAX     400   /* longest token accepted, in bytes */
#define MA_HA_CFG_TOKEN_CAP     (MA_HA_CFG_TOKEN_MAX + 1)
#define MA_HA_CFG_PIPELINE_CAP  64    /* pipeline id, with the terminating NUL */

/* End-of-speech sensitivity. Any stored value other than 1 reads as default. */
typedef enum {
    MA_HA_EOS_DEFAULT = 0,
    MA_HA_EOS_QUICK = 1,
} ma_ha_eos_t;

/* The stored eos byte to the enum: only 1 is quick; 0, 7 or anything else is default (PR-01). A
 * missing key is read by the caller as default without calling this. Pure, so the host test
 * covers it. */
static inline ma_ha_eos_t ma_ha_eos_from_stored(unsigned char stored)
{
    return stored == 1 ? MA_HA_EOS_QUICK : MA_HA_EOS_DEFAULT;
}

typedef struct {
    char url[MA_HA_CFG_URL_CAP];
    char pipeline[MA_HA_CFG_PIPELINE_CAP];
    ma_ha_eos_t eos;
    bool token_set;
} ma_ha_cfg_view_t;

/* Each field is applied only when its has_* flag is set. has_token is set only for a non-empty
 * token: an empty token never overwrites the stored one. An empty url or pipeline clears it. */
typedef struct {
    bool has_url;
    bool has_token;
    bool has_pipeline;
    bool has_eos;
    char url[MA_HA_CFG_URL_CAP];
    char token[MA_HA_CFG_TOKEN_CAP];
    char pipeline[MA_HA_CFG_PIPELINE_CAP];
    ma_ha_eos_t eos;
} ma_ha_cfg_update_t;

/* Idempotent; call once from a single task before the first get/save (ma_ha_web_register does).
 * NVS itself must already be initialised by the application. */
esp_err_t ma_ha_cfg_init(void);

/* Fill *out from NVS. An absent namespace or key reads as an empty string, token_set false and
 * MA_HA_EOS_DEFAULT. */
esp_err_t ma_ha_cfg_get(ma_ha_cfg_view_t *out);

/* Copy the token into out (NUL-terminated). FOR ma_ha_link ONLY: no HTTP handler, capability,
 * Lua binding or log line may call this (CFG-01 prohibition). ESP_ERR_NOT_FOUND when no token
 * is stored; ESP_ERR_INVALID_SIZE when cap is too small. */
esp_err_t ma_ha_cfg_copy_token(char *out, size_t cap);

/* Store the flagged fields and commit once. A save that sets a url of another origin
 * (ma_ha_url_same false against the stored one, including an empty url) and carries no new token
 * erases the stored token, so token_set becomes false: the token is never kept for an origin the
 * user did not paste it for (CR-01). The same origin keeps it. */
esp_err_t ma_ha_cfg_save(const ma_ha_cfg_update_t *u);

/* Called once after each successful save, after the NVS commit and outside the lock, from the
 * task that saved. Pass NULL to clear. */
void ma_ha_cfg_set_change_cb(void (*cb)(void *ctx), void *ctx);

#ifdef __cplusplus
}
#endif
