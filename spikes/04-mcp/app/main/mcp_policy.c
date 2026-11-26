// SPDX-License-Identifier: Apache-2.0
#include "mcp_policy.h"

#include <string.h>

#define HELPER_MAX 63

static bool helper_ok(const char *name)
{
    if (name == NULL || name[0] == '\0') {
        return false;
    }
    size_t n = 0;
    for (const unsigned char *p = (const unsigned char *)name; *p != '\0'; ++p, ++n) {
        if (*p < 0x20 || *p == 0x7f || n >= HELPER_MAX) {
            return false;
        }
    }
    return true;
}

bool mcp_policy_tool_allowed(const char *tool)
{
    return tool != NULL && (strcmp(tool, MCP_TOOL_ON) == 0 || strcmp(tool, MCP_TOOL_OFF) == 0);
}

mcp_policy_t mcp_policy_check_call(bool allow_call, const char *tool, const char *const *listed,
                                   size_t n_listed, const char *helper_name)
{
    if (!allow_call) {
        return MCP_POLICY_NOT_ARMED;
    }
    if (!mcp_policy_tool_allowed(tool)) {
        return MCP_POLICY_TOOL_REFUSED;
    }
    bool found = false;
    for (size_t i = 0; listed != NULL && i < n_listed; ++i) {
        if (listed[i] != NULL && strcmp(listed[i], tool) == 0) {
            found = true;
            break;
        }
    }
    if (!found) {
        return MCP_POLICY_NOT_LISTED;
    }
    return helper_ok(helper_name) ? MCP_POLICY_OK : MCP_POLICY_BAD_HELPER;
}

bool mcp_policy_call_args(char *out, size_t cap, const char *helper_name)
{
    static const char head[] = "{\"name\":\"";
    static const char tail[] = "\",\"domain\":[\"" MCP_HELPER_DOMAIN "\"]}";
    if (out == NULL || cap == 0) {
        return false;
    }
    out[0] = '\0';
    if (!helper_ok(helper_name)) {
        return false;
    }
    size_t pos = 0;
    memcpy(out, head, sizeof head - 1);
    pos = sizeof head - 1;
    for (const char *p = helper_name; *p != '\0'; ++p) {
        const size_t need = (*p == '"' || *p == '\\') ? 2 : 1;
        if (pos + need + sizeof tail > cap) {
            out[0] = '\0';
            return false;
        }
        if (need == 2) {
            out[pos++] = '\\';
        }
        out[pos++] = *p;
    }
    memcpy(out + pos, tail, sizeof tail); /* includes the NUL */
    return true;
}
