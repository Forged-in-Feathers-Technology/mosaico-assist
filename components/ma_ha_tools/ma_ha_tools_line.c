// SPDX-License-Identifier: Apache-2.0
#include "ma_ha_tools_line.h"

#include <stdio.h>
#include <string.h>

#include "cJSON.h"

/* Copy src into dst (cap bytes with the NUL), cutting on a UTF-8 code-point boundary. */
static void copy_utf8(char *dst, size_t cap, const char *src)
{
    size_t n = src != NULL ? strlen(src) : 0;
    if (n >= cap) {
        n = cap - 1;
        while (n > 0 && ((unsigned char)src[n] & 0xC0) == 0x80) {
            --n;
        }
    }
    if (n > 0) {
        memcpy(dst, src, n);
    }
    dst[n] = '\0';
}

static const char *intent_part(const char *tool)
{
    const char *sep = strstr(tool, "__");
    return sep != NULL ? sep + 2 : tool;
}

static const char *str_of(const cJSON *obj, const char *key)
{
    const cJSON *v = obj != NULL ? cJSON_GetObjectItemCaseSensitive(obj, key) : NULL;
    return (cJSON_IsString(v) && v->valuestring != NULL && v->valuestring[0] != '\0') ? v->valuestring : NULL;
}

/* The target the model asked for: args name, area or floor, else the intent part of the tool name. */
static void asked_name(const char *tool, const cJSON *args, char *dst, size_t cap)
{
    const char *n = str_of(args, "name");
    if (n == NULL) {
        n = str_of(args, "area");
    }
    if (n == NULL) {
        n = str_of(args, "floor");
    }
    if (n == NULL) {
        n = (tool != NULL && tool[0] != '\0') ? intent_part(tool) : "tool";
    }
    copy_utf8(dst, cap, n);
}

static bool domain_is(const char *id, const char *domain)
{
    const size_t n = strlen(domain);
    return id != NULL && strncmp(id, domain, n) == 0 && id[n] == '.';
}

/* The outcome word of a successful control call. */
static const char *outcome_word(const char *intent, const char *id)
{
    if (strcmp(intent, "HassOpenCover") == 0) {
        return "open";
    }
    if (strcmp(intent, "HassCloseCover") == 0) {
        return "closed";
    }
    const bool on = strcmp(intent, "HassTurnOn") == 0;
    if (!on && strcmp(intent, "HassTurnOff") != 0) {
        return "done";
    }
    if (domain_is(id, "lock")) {
        return on ? "locked" : "unlocked";
    }
    if (domain_is(id, "cover")) {
        return on ? "open" : "closed";
    }
    if (domain_is(id, "script") || domain_is(id, "scene") || domain_is(id, "button") ||
        domain_is(id, "input_button") || domain_is(id, "alarm_control_panel")) {
        return "done";
    }
    return on ? "on" : "off";
}

static void fill(ma_ha_line_t *out, ma_ha_line_kind_t kind, const char *outcome)
{
    out->kind = kind;
    copy_utf8(out->outcome, sizeof out->outcome, outcome);
}

/* The intent result inside whatever HA handed back, or NULL. *is_error is the MCP isError flag. */
static const cJSON *find_intent(const cJSON *root, cJSON **parsed_text, bool *is_error)
{
    const cJSON *r = cJSON_GetObjectItemCaseSensitive(root, "result");
    if (cJSON_IsObject(r)) {
        root = r;
    }
    *is_error = cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(root, "isError"));
    const cJSON *content = cJSON_GetObjectItemCaseSensitive(root, "content");
    if (cJSON_IsArray(content)) {
        const cJSON *first = cJSON_GetArrayItem(content, 0);
        const char *text = str_of(first, "text");
        if (text == NULL) {
            return NULL;
        }
        *parsed_text = cJSON_Parse(text);
        return *parsed_text;
    }
    if (cJSON_GetObjectItemCaseSensitive(root, "response_type") != NULL ||
        cJSON_GetObjectItemCaseSensitive(root, "data") != NULL) {
        return root;
    }
    return NULL;
}

bool ma_ha_line_describe(const char *tool, const char *args_json, ma_ha_gate_verdict_t verdict,
                         bool transport_ok, const char *result_json, ma_ha_line_t *out)
{
    if (out == NULL || verdict == MA_HA_GATE_READ) {
        return false;
    }
    memset(out, 0, sizeof *out);
    cJSON *args = args_json != NULL ? cJSON_Parse(args_json) : NULL;
    if (args != NULL && !cJSON_IsObject(args)) {
        cJSON_Delete(args);
        args = NULL;
    }
    asked_name(tool, args, out->name, sizeof out->name);

    if (verdict == MA_HA_GATE_BLOCKED || verdict == MA_HA_GATE_NO_SNAPSHOT) {
        fill(out, MA_HA_LINE_BLOCKED, "blocked");
        cJSON_Delete(args);
        return true;
    }
    fill(out, MA_HA_LINE_FAILED, "failed");
    if (verdict != MA_HA_GATE_OK || !transport_ok || result_json == NULL) {
        cJSON_Delete(args);
        return true;
    }

    cJSON *root = cJSON_Parse(result_json);
    cJSON *text_tree = NULL;
    bool is_error = false;
    const cJSON *intent = root != NULL ? find_intent(root, &text_tree, &is_error) : NULL;
    const cJSON *data = intent != NULL ? cJSON_GetObjectItemCaseSensitive(intent, "data") : NULL;
    const cJSON *success = data != NULL ? cJSON_GetObjectItemCaseSensitive(data, "success") : NULL;
    const char *rtype = str_of(intent, "response_type");
    const int n = cJSON_IsArray(success) ? cJSON_GetArraySize(success) : 0;
    if (!is_error && n > 0 && !(rtype != NULL && strcmp(rtype, "error") == 0)) {
        const cJSON *first = cJSON_GetArrayItem(success, 0);
        const char *id = str_of(first, "id");
        const char *fname = str_of(first, "name");
        fill(out, MA_HA_LINE_CONTROL, outcome_word(tool != NULL ? intent_part(tool) : "", id));
        if (n > 1) {
            char many[24];
            snprintf(many, sizeof many, "%d devices", n);
            copy_utf8(out->name, sizeof out->name, many);
        } else if (fname != NULL) {
            copy_utf8(out->name, sizeof out->name, fname);
        }
    }
    cJSON_Delete(text_tree);
    cJSON_Delete(root);
    cJSON_Delete(args);
    return true;
}
