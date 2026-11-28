/*
 * ma_ha_web: the Home Assistant settings endpoints of the device web server.
 *
 *   GET  /api/ha  {"url":"..","token_set":true,"pipeline":"","sensitivity":"default"}
 *   POST /api/ha  any subset of url, token, pipeline, sensitivity (body at most 1024 bytes)
 *   POST /api/ha/test {"url":"..","token":""}  start one Test connection: 202, 400, 409 or 413
 *   GET  /api/ha/test {"state","ok","cause","http_status","ha_version","admin","pipelines","preferred"}
 *
 * The token is write-only: no response body, error string or log line carries it. A POST is all
 * or nothing: one invalid field gives 400 with {"error":"<field>_invalid"} and stores nothing.
 */
#pragma once

#include "esp_err.h"
#include "esp_http_server.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Calls ma_ha_cfg_init, then registers the routes on server. Not weak on purpose: the caller
 * (http_server_core.c) names it directly so the linker cannot silently drop it. */
esp_err_t ma_ha_web_register(httpd_handle_t server);

#ifdef __cplusplus
}
#endif
