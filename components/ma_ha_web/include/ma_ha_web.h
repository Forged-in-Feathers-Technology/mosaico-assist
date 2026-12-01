/*
 * ma_ha_web: the Home Assistant settings endpoints of the device web server.
 *
 *   GET  /api/ha  {"url_local":"..","url_remote":"..","active":"local","token_set":true,
 *                  "pipeline":"","sensitivity":"default", ...the Phase 4 keys: presence_mode,
 *                  presence_clear_s, presence_occupied_entity, presence_control_entity,
 *                  presence_pause, screen_dim_s, screen_off_s, satellite_entity and the read-only
 *                  presence_state, satellite_state, satellite_discovered}
 *   POST /api/ha  any subset of url_local, url_remote, active ("local"|"remote"), token, pipeline,
 *                 sensitivity (body at most 1024 bytes)
 *   POST /api/ha/test {"url":"..","token":""}  start one Test connection: 202, 400, 409 or 413
 *   GET  /api/ha/test {"state","ok","cause","http_status","ha_version","admin","pipelines","preferred"}
 *
 * Both POST routes answer 415 {"error":"unsupported_media_type"} unless the request is
 * Content-Type: application/json (CR-01: no cross-origin simple POST). There is one token bound to
 * both saved addresses. A POST /api/ha that sets an address of an origin matching neither saved
 * address, without a token, clears the token (token_set false); switching "active" never does.
 * POST /api/ha/test with no token uses the stored token only for the origin of one of the two
 * saved addresses, else it answers no_token.
 *
 * The token is write-only: no response body, error string or log line carries it. A POST is all
 * or nothing: one invalid field gives 400 with {"error":"<field>_invalid"} and stores nothing.
 */
#pragma once

#include "esp_err.h"
#include "esp_http_server.h"
#include "ma_ha_web_status.h"   /* ma_ha_web_status_t */

#ifdef __cplusplus
extern "C" {
#endif

/* Register the read-only status of presence and the satellite that GET /api/ha reports
 * (presence_state, satellite_state, satellite_discovered). Set once at boot by the component that
 * owns them; fn runs in the HTTP task on each GET, must be quick and must fill *out (zeroed
 * first) with values from the closed sets of ma_ha_web_status_t. Until a provider is set, or after
 * NULL, the GET reports off, off and "". There is no camera data in the status, by design. */
void ma_ha_web_set_status_provider(void (*fn)(ma_ha_web_status_t *out, void *ctx), void *ctx);

/* Calls ma_ha_cfg_init, then registers the routes on server. Not weak on purpose: the caller
 * (http_server_core.c) names it directly so the linker cannot silently drop it. */
esp_err_t ma_ha_web_register(httpd_handle_t server);

#ifdef __cplusplus
}
#endif
