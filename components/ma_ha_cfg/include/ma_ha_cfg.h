/*
 * ma_ha_cfg: the Home Assistant settings, stored in their own NVS namespace "ma_ha" (D-16), never
 * in app_config_t. Keys: url_local, url_remote, token, pipeline (strings), active (u8, 0 local,
 * 1 remote) and eos (u8, 0 default, 1 quick). There are two saved addresses and ONE token bound to
 * both; the link uses the active address. The old single key "url" is moved into url_local once
 * by ma_ha_cfg_init (active stays local) and erased.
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

/* Which saved address the link uses. Any stored value other than 1 reads as local. */
typedef enum {
    MA_HA_SLOT_LOCAL = 0,
    MA_HA_SLOT_REMOTE = 1,
} ma_ha_slot_t;

static inline ma_ha_slot_t ma_ha_slot_from_stored(unsigned char stored)
{
    return stored == 1 ? MA_HA_SLOT_REMOTE : MA_HA_SLOT_LOCAL;
}

typedef struct {
    char url_local[MA_HA_CFG_URL_CAP];
    char url_remote[MA_HA_CFG_URL_CAP];
    ma_ha_slot_t active;
    char pipeline[MA_HA_CFG_PIPELINE_CAP];
    ma_ha_eos_t eos;
    bool token_set;
} ma_ha_cfg_view_t;

/* The address of the active slot ("" when it is empty). */
static inline const char *ma_ha_cfg_active_url(const ma_ha_cfg_view_t *v)
{
    return v->active == MA_HA_SLOT_REMOTE ? v->url_remote : v->url_local;
}

/* Each field is applied only when its has_* flag is set. has_token is set only for a non-empty
 * token: an empty token never overwrites the stored one. An empty url_local, url_remote or
 * pipeline clears it. */
typedef struct {
    bool has_url_local;
    bool has_url_remote;
    bool has_active;
    bool has_token;
    bool has_pipeline;
    bool has_eos;
    char url_local[MA_HA_CFG_URL_CAP];
    char url_remote[MA_HA_CFG_URL_CAP];
    ma_ha_slot_t active;
    char token[MA_HA_CFG_TOKEN_CAP];
    char pipeline[MA_HA_CFG_PIPELINE_CAP];
    ma_ha_eos_t eos;
} ma_ha_cfg_update_t;

/* What the store must do with the token after ma_ha_cfg_core_apply. */
typedef struct {
    bool erase_token;   /* the stored token is dropped (CR-01) */
    bool set_token;     /* u->token replaces it (the update carried a new one) */
} ma_ha_cfg_effect_t;

/* Pure, no IDF call (host-tested): apply u to *state as a save would. Sets the flagged fields of
 * the view, and for the token: a new token is stored and token_set becomes true; otherwise a save
 * that sets an address of an origin matching neither stored address (ma_ha_token_must_clear)
 * erases it and token_set becomes false. A save that only switches the active slot, or sets an
 * address of an already stored origin, keeps it. ma_ha_cfg_save persists exactly this result. */
ma_ha_cfg_effect_t ma_ha_cfg_core_apply(ma_ha_cfg_view_t *state, const ma_ha_cfg_update_t *u);

/* Idempotent; call once from a single task before the first get/save (ma_ha_web_register does).
 * NVS itself must already be initialised by the application. Migrates a stored single "url" key
 * into url_local once (active stays local) and erases it. */
esp_err_t ma_ha_cfg_init(void);

/* Fill *out from NVS. An absent namespace or key reads as an empty string, token_set false and
 * MA_HA_EOS_DEFAULT. */
esp_err_t ma_ha_cfg_get(ma_ha_cfg_view_t *out);

/* Copy the token into out (NUL-terminated). FOR ma_ha_link ONLY: no HTTP handler, capability,
 * Lua binding or log line may call this (CFG-01 prohibition). ESP_ERR_NOT_FOUND when no token
 * is stored; ESP_ERR_INVALID_SIZE when cap is too small. */
esp_err_t ma_ha_cfg_copy_token(char *out, size_t cap);

/* Store the flagged fields and commit once. The result is ma_ha_cfg_core_apply's: a save that
 * sets an address of a new origin without a new token erases the stored token (token_set false);
 * a save that only switches the active slot never does (CR-01). */
esp_err_t ma_ha_cfg_save(const ma_ha_cfg_update_t *u);

/* Called once after each successful save, after the NVS commit and outside the lock, from the
 * task that saved. Pass NULL to clear. */
void ma_ha_cfg_set_change_cb(void (*cb)(void *ctx), void *ctx);

#ifdef __cplusplus
}
#endif
