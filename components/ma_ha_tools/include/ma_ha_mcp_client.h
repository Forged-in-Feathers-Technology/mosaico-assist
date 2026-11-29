/*
 * ma_ha_mcp_client: the device's own JSON-RPC client for Home Assistant's Assist-only MCP endpoint
 * (POST /api/mcp/assist, RTR-05, spike 04). One esp_http_client handle per voice request: initialize
 * (protocolVersion 2025-11-25), notifications/initialized, tools/list, tools/call. It follows no
 * redirect, uses the public CA bundle for https, accepts an empty serverInfo.version, a 202 for the
 * notification and no Mcp-Session-Id.
 *
 * This file is the one capability-side reader of the Home Assistant token (CFG-01, Pitfall 8): no
 * signature here carries it, and it never reaches a tool argument, a tool output, a log line or an
 * error value. Returned buffers live in PSRAM when it is there; the caller frees them with free().
 * Calls are serialised by one mutex, so a request-end close never frees a handle mid-exchange.
 */
#pragma once

#include <stddef.h>

#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Distinct failures (values are ESP_ERR_* compatible, outside every IDF range in use). */
#define MA_HA_MCP_ERR_BASE          0x7A00
#define MA_HA_MCP_ERR_NO_CONFIG     (MA_HA_MCP_ERR_BASE + 1)  /* no valid base address or no token */
#define MA_HA_MCP_ERR_UNAUTHORIZED  (MA_HA_MCP_ERR_BASE + 2)  /* HTTP 401 */
#define MA_HA_MCP_ERR_FORBIDDEN     (MA_HA_MCP_ERR_BASE + 3)  /* HTTP 403 */
#define MA_HA_MCP_ERR_NOT_FOUND     (MA_HA_MCP_ERR_BASE + 4)  /* HTTP 404: MCP Server integration missing */
#define MA_HA_MCP_ERR_HTTP          (MA_HA_MCP_ERR_BASE + 5)  /* any other status, redirects included */
#define MA_HA_MCP_ERR_TRANSPORT     (MA_HA_MCP_ERR_BASE + 6)  /* connect, TLS or read failure */
#define MA_HA_MCP_ERR_TIMEOUT       (MA_HA_MCP_ERR_BASE + 7)
#define MA_HA_MCP_ERR_PROTOCOL      (MA_HA_MCP_ERR_BASE + 8)  /* not a JSON-RPC answer, or an error member */
#define MA_HA_MCP_ERR_TOO_BIG       (MA_HA_MCP_ERR_BASE + 9)  /* the body did not fit its cap */
#define MA_HA_MCP_ERR_NOT_OPEN      (MA_HA_MCP_ERR_BASE + 10)

/* Open the handle and run initialize plus notifications/initialized. Idempotent while open. */
esp_err_t ma_ha_mcp_open(void);

/* tools/list. *out is the JSON-RPC body (32 KB cap), NUL-terminated; free with free(). */
esp_err_t ma_ha_mcp_list(char **out, size_t *len);

/* tools/call. tool must be [A-Za-z0-9_.-]; args_json is an already gate-approved JSON object.
 * *out is the JSON-RPC body (16 KB cap, 64 KB for GetLiveContext), NUL-terminated; free with free(). */
esp_err_t ma_ha_mcp_call(const char *tool, const char *args_json, char **out, size_t *len);

/* The HTTP status of the last exchange (0 when none completed). Safe to log. */
int ma_ha_mcp_last_status(void);

/* Close the handle (idempotent). */
void ma_ha_mcp_close(void);

#ifdef __cplusplus
}
#endif
