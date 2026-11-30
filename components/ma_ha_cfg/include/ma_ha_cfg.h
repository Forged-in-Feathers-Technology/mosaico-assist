/*
 * ma_ha_cfg: the Home Assistant settings, stored in their own NVS namespace "ma_ha" (D-16), never
 * in app_config_t. Keys: url_local, url_remote, token, pipeline (strings), active (u8, 0 local,
 * 1 remote) and eos (u8, 0 default, 1 quick). Phase 3 adds the fallback brain (brain u8,
 * brain_agent string) and the four SAFE-02 switches (allow_locks, allow_alarm, allow_covers,
 * allow_scripts, u8 each, off unless a stored 1; D-09, D-11, D-13, D-20). There are two saved addresses and ONE token bound to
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
#define MA_HA_CFG_AGENT_CAP     64    /* conversation agent id, with the terminating NUL */

/* Which brain answers when Home Assistant does not understand (D-09, D-11). Any stored value
 * other than 0..3 reads as auto; a missing key is auto. */
typedef enum {
    MA_HA_BRAIN_AUTO = 0,
    MA_HA_BRAIN_CLAW = 1,
    MA_HA_BRAIN_HA = 2,
    MA_HA_BRAIN_OFF = 3,
} ma_ha_brain_t;

static inline ma_ha_brain_t ma_ha_brain_from_stored(unsigned char stored)
{
    return stored <= (unsigned char)MA_HA_BRAIN_OFF ? (ma_ha_brain_t)stored : MA_HA_BRAIN_AUTO;
}

/* Presence mode (D-19, D-20): off, on (always watch) or ha (watch while the remote helper says so).
 * Any stored value other than 0..2 reads as off, and so does a missing key: no install ever turns
 * the camera on by default. Only an explicit POST from the device's own web page changes it. */
typedef enum {
    MA_HA_PRES_MODE_OFF = 0,
    MA_HA_PRES_MODE_ON = 1,
    MA_HA_PRES_MODE_HA = 2,
} ma_ha_pres_mode_t;

static inline ma_ha_pres_mode_t ma_ha_pres_mode_from_stored(unsigned char stored)
{
    return stored <= (unsigned char)MA_HA_PRES_MODE_HA ? (ma_ha_pres_mode_t)stored
                                                       : MA_HA_PRES_MODE_OFF;
}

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
    ma_ha_brain_t brain;
    char brain_agent[MA_HA_CFG_AGENT_CAP];   /* "" = the first agent HA lists, read at each press (03-08, WR-03) */
    bool allow_locks;     /* off unless a stored 1 (D-13) */
    bool allow_alarm;
    bool allow_covers;
    bool allow_scripts;   /* script, scene, button, input_button and automation (D-20) */
    ma_ha_pres_mode_t presence_mode;   /* off unless an explicit save says otherwise (D-19) */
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
    bool has_brain;
    bool has_brain_agent;
    bool has_allow_locks;
    bool has_allow_alarm;
    bool has_allow_covers;
    bool has_allow_scripts;
    bool has_presence_mode;
    char url_local[MA_HA_CFG_URL_CAP];
    char url_remote[MA_HA_CFG_URL_CAP];
    ma_ha_slot_t active;
    char token[MA_HA_CFG_TOKEN_CAP];
    char pipeline[MA_HA_CFG_PIPELINE_CAP];
    ma_ha_eos_t eos;
    ma_ha_brain_t brain;
    char brain_agent[MA_HA_CFG_AGENT_CAP];
    bool allow_locks;
    bool allow_alarm;
    bool allow_covers;
    bool allow_scripts;
    ma_ha_pres_mode_t presence_mode;
} ma_ha_cfg_update_t;

/* What the store must do with the token after ma_ha_cfg_core_apply. */
typedef struct {
    bool erase_token;   /* the stored token is dropped (CR-01) */
    bool set_token;     /* u->token replaces it (the update carried a new one) */
    /* url_local, url_remote, active, the token, pipeline or eos changed: the link must reconnect.
     * A save of only brain, brain_agent or a switch leaves it false (UI-SPEC: those take effect on
     * the next turn). A new token always counts: the stored one cannot be compared. */
    bool connection_changed;
    /* The presence mode changed: presence consumers re-read it, the link is not touched. */
    bool presence_changed;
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

/* Copy the token into out (NUL-terminated). Readers: ma_ha_link (the WebSocket session) and
 * components/ma_ha_tools/ma_ha_mcp_client.c, the one capability-side reader (RTR-05, Pitfall 8;
 * tools/ci/check_token_callers.py names both). No HTTP handler, other capability, Lua binding or
 * log line may call this (CFG-01 prohibition). ESP_ERR_NOT_FOUND when no token is stored;
 * ESP_ERR_INVALID_SIZE when cap is too small. */
esp_err_t ma_ha_cfg_copy_token(char *out, size_t cap);

/* Store the flagged fields and commit once. The result is ma_ha_cfg_core_apply's: a save that
 * sets an address of a new origin without a new token erases the stored token (token_set false);
 * a save that only switches the active slot never does (CR-01). */
esp_err_t ma_ha_cfg_save(const ma_ha_cfg_update_t *u);

/* Called once after each successful save that changed a connection field (effect
 * connection_changed), after the NVS commit and outside the lock, from the task that saved. A save
 * of only brain, brain_agent or a switch does not call it. Pass NULL to clear. */
void ma_ha_cfg_set_change_cb(void (*cb)(void *ctx), void *ctx);

#ifdef __cplusplus
}
#endif
