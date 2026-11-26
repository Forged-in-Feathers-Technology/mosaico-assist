/*
 * The device-side call gate of the MCP spike (plan 01-13, D-06). Pure C, no ESP-IDF header,
 * so that the host test (spikes/04-mcp/app/host) compiles the real file.
 *
 * Home Assistant 2026.11 lists its actuators as intent__HassTurnOn and intent__HassTurnOff
 * (the bare names answer "not found"). The device may send a tools/call only when
 *   - the provisioning said allow_call,
 *   - the tool name is exactly one of those two (byte equality, nothing else),
 *   - that name is in the list the server answered to tools/list,
 *   - the helper name is usable, and the arguments are built here as exactly
 *       {"name":"<helper>","domain":["input_boolean"]}
 * Anything else is refused before a request is made. The host-side guard (spikes/common/
 * ha_guard.py) applies the same rule before the configuration is even sent.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

#define MCP_TOOL_ON "intent__HassTurnOn"
#define MCP_TOOL_OFF "intent__HassTurnOff"
#define MCP_HELPER_DOMAIN "input_boolean"

typedef enum {
    MCP_POLICY_OK = 0,
    MCP_POLICY_NOT_ARMED,    /* allow_call was not set by the provisioning */
    MCP_POLICY_TOOL_REFUSED, /* not exactly one of the two names */
    MCP_POLICY_NOT_LISTED,   /* the server did not list it */
    MCP_POLICY_BAD_HELPER,   /* empty, too long or holds a control character */
} mcp_policy_t;

/* Byte equality with the two names. NULL is refused. */
bool mcp_policy_tool_allowed(const char *tool);

/* Decide one call. `listed` holds `n_listed` names taken from the tools/list answer. */
mcp_policy_t mcp_policy_check_call(bool allow_call, const char *tool, const char *const *listed,
                                   size_t n_listed, const char *helper_name);

/* Write the arguments object into `out`. False (and `out` empty) when the helper name is not
 * usable or does not fit; a quote or backslash in it is escaped. */
bool mcp_policy_call_args(char *out, size_t cap, const char *helper_name);

#ifdef __cplusplus
}
#endif
