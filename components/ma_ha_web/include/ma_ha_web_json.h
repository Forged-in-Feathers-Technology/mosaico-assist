/*
 * ma_ha_web_json: the JSON side of /api/ha, pure (cJSON and ma_ha_proto only, no IDF call) so
 * the host test compiles it. Host test: tools/ci/test_ma_ha_web_host.py.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>

#include "ma_ha_cfg.h"
#include "ma_ha_test_core.h"
#include "ma_ha_web_status.h"

#ifdef __cplusplus
extern "C" {
#endif

/* What the GET reports about the on-device agent's LLM (D-10, D-11): whether a key is stored and
 * the provider id, never the key. llm_provider is at most 31 bytes of letters, digits and
 * underscore (the caller filters it); anything else is written as "". */
typedef struct {
    bool llm_key_set;
    char llm_provider[32];
} ma_ha_web_llm_t;

/* Longest POST body accepted, in bytes. */
#define MA_HA_WEB_BODY_MAX 2048

/* Negative return codes of ma_ha_web_parse_post. */
#define MA_HA_WEB_ERR_JSON   (-1)   /* not JSON, or not an object */
#define MA_HA_WEB_ERR_FIELD  (-2)   /* a field is invalid: *err_field names it */

/*
 * Is a Content-Type header value application/json, with or without parameters ("; charset=...")?
 * Case-insensitive. NULL, empty, text/plain, application/x-www-form-urlencoded and a longer
 * subtype such as application/jsonp are all false. The POST routes require it (CR-01): a page on
 * another origin cannot send it without a CORS preflight, which the device never answers.
 */
bool ma_ha_web_is_json_content_type(const char *value);

/*
 * The GET body: exactly url_local, url_remote, active ("local" or "remote"), token_set, pipeline,
 * sensitivity, brain ("auto", "claw", "ha" or "off"), brain_agent and the four booleans
 * allow_locks, allow_alarm, allow_covers, allow_scripts, then the Phase 4 key presence_mode ("off",
 * "on" or "ha"), presence_clear_s (number), presence_occupied_entity, presence_control_entity,
 * presence_pause ("stop" or "hold"), screen_dim_s and screen_off_s (numbers, 0 = never) and
 * satellite_entity, the read-only presence_state, satellite_state and satellite_discovered (from
 * status, which may be NULL: "off", "off" and ""), then llm_key_set and llm_provider (always last), in that order. llm may be NULL (key not set, provider ""). There is no MCP switch key (D-19). Returns
 * the length, or -1 when it does not fit in cap (out is then empty).
 */
int ma_ha_web_build_get(const ma_ha_cfg_view_t *view, const ma_ha_web_llm_t *llm,
                        const ma_ha_web_status_t *status, char *out, size_t cap);

/*
 * Parse a POST body (len bytes, no NUL needed). Returns 0 and fills *out, or a negative
 * MA_HA_WEB_ERR_*. On error *out is zeroed (nothing to save) and, for MA_HA_WEB_ERR_FIELD,
 * *err_field points to a static name: "url_local", "url_remote", "active", "token", "pipeline",
 * "sensitivity", "brain", "brain_agent", "allow_locks", "allow_alarm", "allow_covers" or
 * "allow_scripts", "presence_mode" (exactly off, on or ha, D-20), "presence_clear_s" (a JSON number
 * of 30, 60, 120, 300 or 600), "presence_occupied_entity" (empty or input_boolean.*),
 * "presence_control_entity" (empty, input_boolean.* or switch.*), "presence_pause" (stop or hold),
 * "screen_dim_s" (0, 30, 60, 120, 300 or 600), "screen_off_s" (0, 300, 600, 1800 or 3600, and
 * above a posted non-zero dim) or "satellite_entity" (empty or assist_satellite.*). brain is the exact lower-case string; brain_agent at most 63 bytes, no quote,
 * backslash or control character, never conversation.home_assistant; the switches are JSON
 * booleans only. There is no field for an MCP server switch (D-19). Any subset may be present;
 * keys other than those (including the old "url") are ignored.
 */
int ma_ha_web_parse_post(const char *body, size_t len, ma_ha_cfg_update_t *out,
                         const char **err_field);

/*
 * The part of the save rules that needs the stored settings: a non-zero screen_off_s at or before
 * a non-zero dim time is refused (D-18), the dim time being the posted one when the update sets it
 * and the stored one otherwise. Returns the invalid field name ("screen_off_s") or NULL. The
 * handler calls it on a parsed update before saving, so the POST stays all or nothing.
 */
const char *ma_ha_web_check_update(const ma_ha_cfg_view_t *stored, const ma_ha_cfg_update_t *u);

/*
 * The error body: {"error":"<field>_invalid"}, or {"error":"invalid_json"} when field is NULL.
 * It names the field only and never echoes a submitted value. Returns the length, or -1.
 */
int ma_ha_web_build_error(const char *field, char *out, size_t cap);

/*
 * Parse a POST /api/ha/test body {"url":"...","token":"..."} (len bytes, no NUL needed). The url is
 * required and must pass ma_ha_url_validate; the token is optional (absent or "" means the stored
 * one) and is printable ASCII without spaces, quotes or backslashes, at most
 * MA_HA_CFG_TOKEN_MAX bytes. Nothing is
 * stored. Returns 0 and fills url and token (token "" when absent), or a negative
 * MA_HA_WEB_ERR_*; on error both buffers are zeroed and, for MA_HA_WEB_ERR_FIELD, *err_field
 * names "url" or "token". Unknown keys are ignored.
 */
int ma_ha_web_parse_test_post(const char *body, size_t len, char *url, size_t url_cap, char *token,
                              size_t token_cap, const char **err_field);

/*
 * The GET /api/ha/test body: state, ok, cause, http_status, ha_version, admin, pipelines (id and
 * name), preferred, agents (id and name, the built-in agent is never in it) and agents_ok, always
 * all ten keys. Only a DONE result carries values; IDLE and RUNNING give ok false, cause "",
 * status 0, empty version and lists and agents_ok false. Entries that do not fit in cap are left
 * out from the end, agents first. Never contains the token. Returns the length, or -1.
 */
int ma_ha_web_build_test_result(const ma_ha_test_result_t *r, char *out, size_t cap);

#ifdef __cplusplus
}
#endif
