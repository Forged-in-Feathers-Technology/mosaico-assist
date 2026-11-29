/*
 * ma_ha_tools: the capability group the on-device agent uses to read and control Home Assistant
 * (RTR-05). Two LLM-callable tools: ha_list_tools and ha_call_tool. Every ha_call_tool goes through
 * the SAFE-02 gate (ma_ha_tools_gate.h) with the four switches read from ma_ha_cfg at call time,
 * HA receives only the gate's rewritten arguments, and every outcome (control, read, blocked,
 * failed) reaches the observer as one tool line tagged with the calling request id (UI-03, D-08).
 *
 * The group talks to Home Assistant through ma_ha_mcp_client.h, the one capability-side reader of
 * the token. No signature here carries it.
 */
#pragma once

#include <stddef.h>
#include <stdint.h>

#include "app_capabilities.h"
#include "esp_err.h"
#include "ma_ha_tools_line.h"

#ifdef __cplusplus
extern "C" {
#endif

#define MA_HA_TOOLS_GROUP_ID "cap_ha_tools"

/* Registers the group and its two tools. main does not use it as the .reg directly: it registers
 * ma_agent_register_ha_tools, which installs the per-channel authorizer first (review WR-02). */
esp_err_t ma_ha_tools_app_register(const app_claw_config_t *config, const app_claw_storage_paths_t *paths);

/* One call per ha_call_tool, from the claw core task, after the call ended. line is valid for the
 * duration of the call only. Pass NULL to clear. Set once at startup. */
typedef void (*ma_ha_tools_observer_t)(uint32_t request_id, const ma_ha_line_t *line, void *ctx);
void ma_ha_tools_set_observer(ma_ha_tools_observer_t cb, void *ctx);

/* The bounded picture of the Assist-exposed entities (name, area, domain, state; at most 3,072
 * bytes), refreshed from GetLiveContext when older than 300 s. ESP_ERR_NOT_FOUND when Home
 * Assistant gave nothing (integration missing, HA down, no entities). cap must be at least 64. */
esp_err_t ma_ha_tools_snapshot_copy(char *out, size_t cap);

/* End of one voice request: closes the HTTP client handle (idempotent). */
void ma_ha_tools_request_end(void);

#ifdef __cplusplus
}
#endif
