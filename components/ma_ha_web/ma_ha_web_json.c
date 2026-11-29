/* See ma_ha_web_json.h. Pure: no logging, no IDF call. */
#include "ma_ha_web_json.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cJSON.h"
#include "ma_ha_proto.h"

static int emit(cJSON *root, char *out, size_t cap)
{
    if (out == NULL || cap == 0) {
        cJSON_Delete(root);
        return -1;
    }
    out[0] = '\0';
    if (root == NULL) {
        return -1;
    }
    char *text = cJSON_PrintUnformatted(root);
    cJSON_Delete(root);
    if (text == NULL) {
        return -1;
    }
    size_t n = strlen(text);
    int rc = -1;
    if (n < cap) {
        memcpy(out, text, n + 1);
        rc = (int)n;
    }
    free(text);
    return rc;
}

int ma_ha_web_build_get(const ma_ha_cfg_view_t *view, char *out, size_t cap)
{
    if (view == NULL) {
        return emit(NULL, out, cap);
    }
    cJSON *root = cJSON_CreateObject();
    if (root == NULL ||
        cJSON_AddStringToObject(root, "url_local", view->url_local) == NULL ||
        cJSON_AddStringToObject(root, "url_remote", view->url_remote) == NULL ||
        cJSON_AddStringToObject(root, "active",
                                view->active == MA_HA_SLOT_REMOTE ? "remote" : "local") == NULL ||
        cJSON_AddBoolToObject(root, "token_set", view->token_set) == NULL ||
        cJSON_AddStringToObject(root, "pipeline", view->pipeline) == NULL ||
        cJSON_AddStringToObject(root, "sensitivity",
                                view->eos == MA_HA_EOS_QUICK ? "quick" : "default") == NULL) {
        cJSON_Delete(root);
        return emit(NULL, out, cap);
    }
    return emit(root, out, cap);
}

/* Copy a string item into dst when it fits; false when it does not or is not a string. */
static bool copy_str(const cJSON *item, char *dst, size_t cap)
{
    if (!cJSON_IsString(item) || item->valuestring == NULL) {
        return false;
    }
    size_t n = strlen(item->valuestring);
    if (n >= cap) {
        return false;
    }
    memcpy(dst, item->valuestring, n + 1);
    return true;
}

/* A token is printable ASCII with no whitespace: 0x21..0x7e, and no '"' or '\\'. Those two are
 * escaped in the auth message, so a long token made of them could outgrow the link's auth buffer
 * and never authenticate (WR-05). A Home Assistant long-lived token is a base64url JWT and has
 * neither. */
static bool token_chars_ok(const char *t)
{
    for (; *t != '\0'; t++) {
        unsigned char c = (unsigned char)*t;
        if (c < 0x21 || c > 0x7e || c == '"' || c == '\\') {
            return false;
        }
    }
    return true;
}

bool ma_ha_web_is_json_content_type(const char *value)
{
    static const char want[] = "application/json";
    if (value == NULL) {
        return false;
    }
    while (*value == ' ' || *value == '\t') {
        value++;
    }
    const size_t n = sizeof(want) - 1;
    for (size_t i = 0; i < n; i++) {
        char c = value[i];
        if (c >= 'A' && c <= 'Z') {
            c = (char)(c - 'A' + 'a');
        }
        if (c != want[i]) {
            return false;
        }
    }
    const char end = value[n];
    return end == '\0' || end == ';' || end == ' ' || end == '\t';
}

int ma_ha_web_parse_post(const char *body, size_t len, ma_ha_cfg_update_t *out,
                         const char **err_field)
{
    static const char *const f_url_local = "url_local";
    static const char *const f_url_remote = "url_remote";
    static const char *const f_active = "active";
    static const char *const f_token = "token";
    static const char *const f_pipeline = "pipeline";
    static const char *const f_sens = "sensitivity";
    if (out == NULL) {
        return MA_HA_WEB_ERR_JSON;
    }
    memset(out, 0, sizeof(*out));
    if (err_field != NULL) {
        *err_field = NULL;
    }
    if (body == NULL || len == 0) {
        return MA_HA_WEB_ERR_JSON;
    }
    cJSON *root = cJSON_ParseWithLength(body, len);
    if (root == NULL || !cJSON_IsObject(root)) {
        cJSON_Delete(root);
        return MA_HA_WEB_ERR_JSON;
    }
    const char *bad = NULL;
    const cJSON *item;

    if ((item = cJSON_GetObjectItemCaseSensitive(root, f_url_local)) != NULL) {
        /* An empty address is accepted: it clears the slot. */
        if (!copy_str(item, out->url_local, sizeof(out->url_local)) ||
            (out->url_local[0] != '\0' && !ma_ha_url_validate(out->url_local, NULL))) {
            bad = f_url_local;
        }
        out->has_url_local = true;
    }
    if (bad == NULL && (item = cJSON_GetObjectItemCaseSensitive(root, f_url_remote)) != NULL) {
        if (!copy_str(item, out->url_remote, sizeof(out->url_remote)) ||
            (out->url_remote[0] != '\0' && !ma_ha_url_validate(out->url_remote, NULL))) {
            bad = f_url_remote;
        }
        out->has_url_remote = true;
    }
    if (bad == NULL && (item = cJSON_GetObjectItemCaseSensitive(root, f_active)) != NULL) {
        if (cJSON_IsString(item) && item->valuestring != NULL &&
            strcmp(item->valuestring, "local") == 0) {
            out->active = MA_HA_SLOT_LOCAL;
            out->has_active = true;
        } else if (cJSON_IsString(item) && item->valuestring != NULL &&
                   strcmp(item->valuestring, "remote") == 0) {
            out->active = MA_HA_SLOT_REMOTE;
            out->has_active = true;
        } else {
            bad = f_active;
        }
    }
    if (bad == NULL && (item = cJSON_GetObjectItemCaseSensitive(root, f_token)) != NULL) {
        if (!copy_str(item, out->token, sizeof(out->token)) || !token_chars_ok(out->token)) {
            bad = f_token;
        }
        out->has_token = (out->token[0] != '\0');
    }
    if (bad == NULL && (item = cJSON_GetObjectItemCaseSensitive(root, f_pipeline)) != NULL) {
        if (!copy_str(item, out->pipeline, sizeof(out->pipeline))) {
            bad = f_pipeline;
        }
        out->has_pipeline = true;
    }
    if (bad == NULL && (item = cJSON_GetObjectItemCaseSensitive(root, f_sens)) != NULL) {
        if (cJSON_IsString(item) && item->valuestring != NULL &&
            strcmp(item->valuestring, "default") == 0) {
            out->eos = MA_HA_EOS_DEFAULT;
            out->has_eos = true;
        } else if (cJSON_IsString(item) && item->valuestring != NULL &&
                   strcmp(item->valuestring, "quick") == 0) {
            out->eos = MA_HA_EOS_QUICK;
            out->has_eos = true;
        } else {
            bad = f_sens;
        }
    }
    cJSON_Delete(root);
    if (bad != NULL) {
        memset(out, 0, sizeof(*out));
        if (err_field != NULL) {
            *err_field = bad;
        }
        return MA_HA_WEB_ERR_FIELD;
    }
    return 0;
}

int ma_ha_web_build_error(const char *field, char *out, size_t cap)
{
    char code[40];
    if (field == NULL) {
        snprintf(code, sizeof(code), "invalid_json");
    } else if (strcmp(field, "url") == 0 || strcmp(field, "url_local") == 0 ||
               strcmp(field, "url_remote") == 0 || strcmp(field, "active") == 0 ||
               strcmp(field, "token") == 0 || strcmp(field, "pipeline") == 0 ||
               strcmp(field, "sensitivity") == 0) {
        /* Only the known field names are ever written; anything else is not echoed. */
        snprintf(code, sizeof(code), "%s_invalid", field);
    } else {
        snprintf(code, sizeof(code), "invalid_request");
    }
    cJSON *root = cJSON_CreateObject();
    if (root == NULL || cJSON_AddStringToObject(root, "error", code) == NULL) {
        cJSON_Delete(root);
        return emit(NULL, out, cap);
    }
    return emit(root, out, cap);
}

int ma_ha_web_parse_test_post(const char *body, size_t len, char *url, size_t url_cap, char *token,
                              size_t token_cap, const char **err_field)
{
    static const char *const f_url = "url";
    static const char *const f_token = "token";
    if (url == NULL || url_cap == 0 || token == NULL || token_cap == 0) {
        return MA_HA_WEB_ERR_JSON;
    }
    url[0] = '\0';
    token[0] = '\0';
    if (err_field != NULL) {
        *err_field = NULL;
    }
    if (body == NULL || len == 0) {
        return MA_HA_WEB_ERR_JSON;
    }
    cJSON *root = cJSON_ParseWithLength(body, len);
    if (root == NULL || !cJSON_IsObject(root)) {
        cJSON_Delete(root);
        return MA_HA_WEB_ERR_JSON;
    }
    const char *bad = NULL;
    const cJSON *item = cJSON_GetObjectItemCaseSensitive(root, f_url);
    if (item == NULL || !copy_str(item, url, url_cap) || url[0] == '\0' ||
        !ma_ha_url_validate(url, NULL)) {
        bad = f_url;
    }
    if (bad == NULL && (item = cJSON_GetObjectItemCaseSensitive(root, f_token)) != NULL) {
        size_t cap = token_cap < MA_HA_CFG_TOKEN_CAP ? token_cap : MA_HA_CFG_TOKEN_CAP;
        if (!copy_str(item, token, cap) || !token_chars_ok(token)) {
            bad = f_token;
        }
    }
    cJSON_Delete(root);
    if (bad != NULL) {
        memset(url, 0, url_cap);
        memset(token, 0, token_cap);
        if (err_field != NULL) {
            *err_field = bad;
        }
        return MA_HA_WEB_ERR_FIELD;
    }
    return 0;
}

static cJSON *test_result_object(const ma_ha_test_result_t *r, size_t keep)
{
    const bool done = r->state == MA_HA_TEST_DONE;
    const char *state = r->state == MA_HA_TEST_RUNNING ? "running" : done ? "done" : "idle";
    cJSON *root = cJSON_CreateObject();
    cJSON *list = cJSON_CreateArray();
    if (root == NULL || list == NULL) {
        cJSON_Delete(root);
        cJSON_Delete(list);
        return NULL;
    }
    if (cJSON_AddStringToObject(root, "state", state) == NULL ||
        cJSON_AddBoolToObject(root, "ok", done && r->ok) == NULL ||
        cJSON_AddStringToObject(root, "cause", done ? ma_ha_cause_name(r->cause) : "") == NULL ||
        cJSON_AddNumberToObject(root, "http_status", done ? (double)r->http_status : 0) == NULL ||
        cJSON_AddStringToObject(root, "ha_version", done ? r->ha_version : "") == NULL ||
        cJSON_AddBoolToObject(root, "admin", done && r->admin) == NULL) {
        cJSON_Delete(root);
        cJSON_Delete(list);
        return NULL;
    }
    cJSON_AddItemToObject(root, "pipelines", list);   /* owned by root from here */
    for (size_t i = 0; done && i < keep; i++) {
        cJSON *p = cJSON_CreateObject();
        if (p == NULL) {
            cJSON_Delete(root);
            return NULL;
        }
        cJSON_AddItemToArray(list, p);
        if (cJSON_AddStringToObject(p, "id", r->list.pipelines[i].id) == NULL ||
            cJSON_AddStringToObject(p, "name", r->list.pipelines[i].name) == NULL) {
            cJSON_Delete(root);
            return NULL;
        }
    }
    if (cJSON_AddStringToObject(root, "preferred", done ? r->list.preferred : "") == NULL) {
        cJSON_Delete(root);
        return NULL;
    }
    return root;
}

int ma_ha_web_build_test_result(const ma_ha_test_result_t *r, char *out, size_t cap)
{
    if (r == NULL || out == NULL || cap == 0) {
        return emit(NULL, out, cap);
    }
    size_t keep = r->list.count < MA_HA_PIPELINES_MAX ? r->list.count : MA_HA_PIPELINES_MAX;
    for (;;) {
        int n = emit(test_result_object(r, keep), out, cap);
        if (n >= 0 || keep == 0) {
            return n;
        }
        keep--;   /* the escaped names did not fit: leave the last pipeline out and retry */
    }
}
