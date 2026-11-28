/*
 * ma_ha_web_json: the JSON side of /api/ha, pure (cJSON and ma_ha_proto only, no IDF call) so
 * the host test compiles it. Host test: tools/ci/test_ma_ha_web_host.py.
 */
#pragma once

#include <stddef.h>

#include "ma_ha_cfg.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Longest POST body accepted, in bytes. */
#define MA_HA_WEB_BODY_MAX 1024

/* Negative return codes of ma_ha_web_parse_post. */
#define MA_HA_WEB_ERR_JSON   (-1)   /* not JSON, or not an object */
#define MA_HA_WEB_ERR_FIELD  (-2)   /* a field is invalid: *err_field names it */

/*
 * The GET body: exactly url, token_set, pipeline and sensitivity, in that order. Returns the
 * length, or -1 when it does not fit in cap (out is then empty).
 */
int ma_ha_web_build_get(const ma_ha_cfg_view_t *view, char *out, size_t cap);

/*
 * Parse a POST body (len bytes, no NUL needed). Returns 0 and fills *out, or a negative
 * MA_HA_WEB_ERR_*. On error *out is zeroed (nothing to save) and, for MA_HA_WEB_ERR_FIELD,
 * *err_field points to a static name: "url", "token", "pipeline" or "sensitivity". Keys
 * other than those four are ignored.
 */
int ma_ha_web_parse_post(const char *body, size_t len, ma_ha_cfg_update_t *out,
                         const char **err_field);

/*
 * The error body: {"error":"<field>_invalid"}, or {"error":"invalid_json"} when field is NULL.
 * It names the field only and never echoes a submitted value. Returns the length, or -1.
 */
int ma_ha_web_build_error(const char *field, char *out, size_t cap);

#ifdef __cplusplus
}
#endif
