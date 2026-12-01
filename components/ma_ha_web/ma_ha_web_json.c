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

static const char *pres_mode_name(ma_ha_pres_mode_t m)
{
    switch (m) {
    case MA_HA_PRES_MODE_ON: return "on";
    case MA_HA_PRES_MODE_HA: return "ha";
    default:                 return "off";
    }
}

static const char *brain_name(ma_ha_brain_t b)
{
    switch (b) {
    case MA_HA_BRAIN_CLAW: return "claw";
    case MA_HA_BRAIN_HA:   return "ha";
    case MA_HA_BRAIN_OFF:  return "off";
    default:               return "auto";
    }
}

/* The provider id is shown in a banner: letters, digits and underscore only, at most 31 bytes and
 * terminated inside the field; anything else is not written (T-03-09). */
static bool provider_ok(const char *p)
{
    size_t n = strnlen(p, 32);
    if (n >= 32) {
        return false;
    }
    for (size_t i = 0; i < n; i++) {
        const char c = p[i];
        const bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
                        c == '_';
        if (!ok) {
            return false;
        }
    }
    return true;
}

/* One of the closed set, else "off": a provider's value is never echoed as written. */
static const char *state_in(const char *v, size_t cap, const char *const *set, size_t n)
{
    if (v == NULL || strnlen(v, cap) >= cap) {
        return "off";
    }
    for (size_t i = 0; i < n; i++) {
        if (strcmp(v, set[i]) == 0) {
            return set[i];
        }
    }
    return "off";
}

int ma_ha_web_build_get(const ma_ha_cfg_view_t *view, const ma_ha_web_llm_t *llm,
                        const ma_ha_web_status_t *status, char *out, size_t cap)
{
    static const char *const presence_set[] = {"off", "wait", "clear", "occupied", "nocam", "error", "ask", "denied"};
    static const char *const satellite_set[] = {"off", "waiting", "added"};
    static const char *const sat_domain[] = {"assist_satellite"};
    if (view == NULL) {
        return emit(NULL, out, cap);
    }
    const char *presence = status == NULL ? "off"
        : state_in(status->presence_state, sizeof(status->presence_state), presence_set, 8);
    const char *satellite = status == NULL ? "off"
        : state_in(status->satellite_state, sizeof(status->satellite_state), satellite_set, 3);
    const char *discovered = "";
    if (status != NULL && strnlen(status->satellite_discovered, sizeof(status->satellite_discovered)) <
                              sizeof(status->satellite_discovered) &&
        ma_ha_entity_id_valid(status->satellite_discovered, sat_domain, 1)) {
        discovered = status->satellite_discovered;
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
                                view->eos == MA_HA_EOS_QUICK ? "quick" : "default") == NULL ||
        cJSON_AddStringToObject(root, "brain", brain_name(view->brain)) == NULL ||
        cJSON_AddStringToObject(root, "brain_agent", view->brain_agent) == NULL ||
        cJSON_AddBoolToObject(root, "allow_locks", view->allow_locks) == NULL ||
        cJSON_AddBoolToObject(root, "allow_alarm", view->allow_alarm) == NULL ||
        cJSON_AddBoolToObject(root, "allow_covers", view->allow_covers) == NULL ||
        cJSON_AddBoolToObject(root, "allow_scripts", view->allow_scripts) == NULL ||
        cJSON_AddStringToObject(root, "presence_mode", pres_mode_name(view->presence_mode)) == NULL ||
        cJSON_AddNumberToObject(root, "presence_clear_s", view->presence_clear_s) == NULL ||
        cJSON_AddStringToObject(root, "presence_occupied_entity", view->presence_occupied_entity) == NULL ||
        cJSON_AddStringToObject(root, "presence_control_entity", view->presence_control_entity) == NULL ||
        cJSON_AddStringToObject(root, "presence_pause",
                                view->presence_pause == MA_HA_PRES_PAUSE_HOLD ? "hold" : "stop") == NULL ||
        cJSON_AddNumberToObject(root, "screen_dim_s", (double)view->screen_dim_s) == NULL ||
        cJSON_AddNumberToObject(root, "screen_off_s", (double)view->screen_off_s) == NULL ||
        cJSON_AddStringToObject(root, "satellite_entity", view->satellite_entity) == NULL ||
        cJSON_AddStringToObject(root, "presence_state", presence) == NULL ||
        cJSON_AddStringToObject(root, "satellite_state", satellite) == NULL ||
        cJSON_AddStringToObject(root, "satellite_discovered", discovered) == NULL ||
        cJSON_AddBoolToObject(root, "llm_key_set", llm != NULL && llm->llm_key_set) == NULL ||
        cJSON_AddStringToObject(root, "llm_provider",
                                llm != NULL && provider_ok(llm->llm_provider) ? llm->llm_provider : "") == NULL) {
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

/* An agent id: no quote, backslash or byte below 0x20 (it is sent in a JSON string), and never the
 * built-in agent, which the router already tries first (D-11). Empty is fine: it means "the first
 * agent HA lists" (the voice service asks the link for it at each press, review WR-03). */
static bool agent_id_ok(const char *a)
{
    for (const char *p = a; *p != '\0'; p++) {
        unsigned char c = (unsigned char)*p;
        if (c < 0x20 || c == '"' || c == '\\') {
            return false;
        }
    }
    return strcmp(a, MA_HA_BUILTIN_AGENT) != 0;
}

/* A JSON number holding exactly one whole value of a closed set, never a string or a fraction. */
static bool get_whole(const cJSON *item, unsigned long *dst)
{
    if (!cJSON_IsNumber(item) || item->valuedouble < 0 || item->valuedouble > 86400.0) {
        return false;
    }
    const unsigned long v = (unsigned long)item->valuedouble;
    if ((double)v != item->valuedouble) {
        return false;
    }
    *dst = v;
    return true;
}

/* A JSON boolean only: 1, "true" and null are refused (D-13). */
static bool get_bool(const cJSON *item, bool *dst)
{
    if (!cJSON_IsBool(item)) {
        return false;
    }
    *dst = cJSON_IsTrue(item);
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
    static const char *const f_brain = "brain";
    static const char *const f_brain_agent = "brain_agent";
    static const char *const f_locks = "allow_locks";
    static const char *const f_alarm = "allow_alarm";
    static const char *const f_covers = "allow_covers";
    static const char *const f_scripts = "allow_scripts";
    static const char *const f_pres_mode = "presence_mode";
    static const char *const f_pres_clear = "presence_clear_s";
    static const char *const f_pres_occ = "presence_occupied_entity";
    static const char *const f_pres_ctl = "presence_control_entity";
    static const char *const f_pres_pause = "presence_pause";
    static const char *const f_scr_dim = "screen_dim_s";
    static const char *const f_scr_off = "screen_off_s";
    static const char *const f_sat = "satellite_entity";
    static const char *const dom_occ[] = {"input_boolean"};
    static const char *const dom_ctl[] = {"input_boolean", "switch"};
    static const char *const dom_sat[] = {"assist_satellite"};
    unsigned long whole = 0;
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
    if (bad == NULL && (item = cJSON_GetObjectItemCaseSensitive(root, f_brain)) != NULL) {
        const char *v = cJSON_IsString(item) ? item->valuestring : NULL;
        if (v != NULL && strcmp(v, "auto") == 0) {
            out->brain = MA_HA_BRAIN_AUTO;
        } else if (v != NULL && strcmp(v, "claw") == 0) {
            out->brain = MA_HA_BRAIN_CLAW;
        } else if (v != NULL && strcmp(v, "ha") == 0) {
            out->brain = MA_HA_BRAIN_HA;
        } else if (v != NULL && strcmp(v, "off") == 0) {
            out->brain = MA_HA_BRAIN_OFF;
        } else {
            bad = f_brain;
        }
        out->has_brain = (bad == NULL);
    }
    if (bad == NULL && (item = cJSON_GetObjectItemCaseSensitive(root, f_brain_agent)) != NULL) {
        if (!copy_str(item, out->brain_agent, sizeof(out->brain_agent)) ||
            !agent_id_ok(out->brain_agent)) {
            bad = f_brain_agent;
        }
        out->has_brain_agent = true;
    }
    if (bad == NULL && (item = cJSON_GetObjectItemCaseSensitive(root, f_locks)) != NULL) {
        out->has_allow_locks = get_bool(item, &out->allow_locks);
        bad = out->has_allow_locks ? NULL : f_locks;
    }
    if (bad == NULL && (item = cJSON_GetObjectItemCaseSensitive(root, f_alarm)) != NULL) {
        out->has_allow_alarm = get_bool(item, &out->allow_alarm);
        bad = out->has_allow_alarm ? NULL : f_alarm;
    }
    if (bad == NULL && (item = cJSON_GetObjectItemCaseSensitive(root, f_covers)) != NULL) {
        out->has_allow_covers = get_bool(item, &out->allow_covers);
        bad = out->has_allow_covers ? NULL : f_covers;
    }
    if (bad == NULL && (item = cJSON_GetObjectItemCaseSensitive(root, f_scripts)) != NULL) {
        out->has_allow_scripts = get_bool(item, &out->allow_scripts);
        bad = out->has_allow_scripts ? NULL : f_scripts;
    }
    if (bad == NULL && (item = cJSON_GetObjectItemCaseSensitive(root, f_pres_mode)) != NULL) {
        /* D-20: exactly off, on or ha. */
        const char *v = cJSON_IsString(item) ? item->valuestring : NULL;
        if (v != NULL && strcmp(v, "off") == 0) {
            out->presence_mode = MA_HA_PRES_MODE_OFF;
        } else if (v != NULL && strcmp(v, "on") == 0) {
            out->presence_mode = MA_HA_PRES_MODE_ON;
        } else if (v != NULL && strcmp(v, "ha") == 0) {
            out->presence_mode = MA_HA_PRES_MODE_HA;
        } else {
            bad = f_pres_mode;
        }
        out->has_presence_mode = (bad == NULL);
    }
    if (bad == NULL && (item = cJSON_GetObjectItemCaseSensitive(root, f_pres_clear)) != NULL) {
        if (get_whole(item, &whole) && ma_ha_pres_clear_valid((unsigned)whole)) {   /* D-15 */
            out->presence_clear_s = (unsigned short)whole;
            out->has_presence_clear_s = true;
        } else {
            bad = f_pres_clear;
        }
    }
    if (bad == NULL && (item = cJSON_GetObjectItemCaseSensitive(root, f_pres_occ)) != NULL) {
        out->has_presence_occupied_entity = true;   /* empty clears; else the shared rule (T-04-13) */
        if (!copy_str(item, out->presence_occupied_entity, sizeof(out->presence_occupied_entity)) ||
            (out->presence_occupied_entity[0] != '\0' && !ma_ha_entity_id_valid(out->presence_occupied_entity, dom_occ, 1))) {
            bad = f_pres_occ;
        }
    }
    if (bad == NULL && (item = cJSON_GetObjectItemCaseSensitive(root, f_pres_ctl)) != NULL) {
        out->has_presence_control_entity = true;
        if (!copy_str(item, out->presence_control_entity, sizeof(out->presence_control_entity)) ||
            (out->presence_control_entity[0] != '\0' && !ma_ha_entity_id_valid(out->presence_control_entity, dom_ctl, 2))) {
            bad = f_pres_ctl;
        }
    }
    if (bad == NULL && (item = cJSON_GetObjectItemCaseSensitive(root, f_pres_pause)) != NULL) {
        const char *v = cJSON_IsString(item) ? item->valuestring : NULL;   /* D-24 */
        if (v != NULL && strcmp(v, "stop") == 0) {
            out->presence_pause = MA_HA_PRES_PAUSE_STOP;
        } else if (v != NULL && strcmp(v, "hold") == 0) {
            out->presence_pause = MA_HA_PRES_PAUSE_HOLD;
        } else {
            bad = f_pres_pause;
        }
        out->has_presence_pause = (bad == NULL);
    }
    if (bad == NULL && (item = cJSON_GetObjectItemCaseSensitive(root, f_scr_dim)) != NULL) {
        if (get_whole(item, &whole) && ma_ha_screen_dim_valid(whole)) {   /* D-18 */
            out->screen_dim_s = whole;
            out->has_screen_dim_s = true;
        } else {
            bad = f_scr_dim;
        }
    }
    if (bad == NULL && (item = cJSON_GetObjectItemCaseSensitive(root, f_scr_off)) != NULL) {
        if (get_whole(item, &whole) && ma_ha_screen_off_valid(whole)) {
            out->screen_off_s = whole;
            out->has_screen_off_s = true;
        } else {
            bad = f_scr_off;
        }
    }
    if (bad == NULL && (item = cJSON_GetObjectItemCaseSensitive(root, f_sat)) != NULL) {
        out->has_satellite_entity = true;   /* D-22: the manual fallback, assist_satellite only */
        if (!copy_str(item, out->satellite_entity, sizeof(out->satellite_entity)) ||
            (out->satellite_entity[0] != '\0' && !ma_ha_entity_id_valid(out->satellite_entity, dom_sat, 1))) {
            bad = f_sat;
        }
    }
    if (bad == NULL && out->has_screen_dim_s && out->has_screen_off_s &&
        !ma_ha_screen_times_ok(out->screen_dim_s, out->screen_off_s)) {
        bad = f_scr_off;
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

const char *ma_ha_web_check_update(const ma_ha_cfg_view_t *stored, const ma_ha_cfg_update_t *u)
{
    if (stored == NULL || u == NULL || !u->has_screen_off_s) {
        return NULL;
    }
    const unsigned long dim = u->has_screen_dim_s ? u->screen_dim_s : stored->screen_dim_s;
    return ma_ha_screen_times_ok(dim, u->screen_off_s) ? NULL : "screen_off_s";
}

int ma_ha_web_build_error(const char *field, char *out, size_t cap)
{
    char code[48];
    if (field == NULL) {
        snprintf(code, sizeof(code), "invalid_json");
    } else if (strcmp(field, "url") == 0 || strcmp(field, "url_local") == 0 ||
               strcmp(field, "url_remote") == 0 || strcmp(field, "active") == 0 ||
               strcmp(field, "token") == 0 || strcmp(field, "pipeline") == 0 ||
               strcmp(field, "sensitivity") == 0 || strcmp(field, "brain") == 0 ||
               strcmp(field, "brain_agent") == 0 || strcmp(field, "allow_locks") == 0 ||
               strcmp(field, "allow_alarm") == 0 || strcmp(field, "allow_covers") == 0 ||
               strcmp(field, "allow_scripts") == 0 || strcmp(field, "presence_mode") == 0 ||
               strcmp(field, "presence_clear_s") == 0 ||
               strcmp(field, "presence_occupied_entity") == 0 ||
               strcmp(field, "presence_control_entity") == 0 ||
               strcmp(field, "presence_pause") == 0 || strcmp(field, "screen_dim_s") == 0 ||
               strcmp(field, "screen_off_s") == 0 || strcmp(field, "satellite_entity") == 0) {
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

static cJSON *test_result_object(const ma_ha_test_result_t *r, size_t keep, size_t keep_agents)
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
    cJSON *agents = cJSON_CreateArray();
    if (agents == NULL) {
        cJSON_Delete(root);
        return NULL;
    }
    cJSON_AddItemToObject(root, "agents", agents);   /* owned by root from here */
    const bool have_agents = done && r->agents_ok;
    for (size_t i = 0; have_agents && i < keep_agents; i++) {
        cJSON *a = cJSON_CreateObject();
        if (a == NULL) {
            cJSON_Delete(root);
            return NULL;
        }
        cJSON_AddItemToArray(agents, a);
        if (cJSON_AddStringToObject(a, "id", r->agents.agents[i].id) == NULL ||
            cJSON_AddStringToObject(a, "name", r->agents.agents[i].name) == NULL) {
            cJSON_Delete(root);
            return NULL;
        }
    }
    if (cJSON_AddBoolToObject(root, "agents_ok", have_agents) == NULL) {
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
    size_t keep_agents = r->agents.count < MA_HA_AGENTS_MAX ? r->agents.count : MA_HA_AGENTS_MAX;
    for (;;) {
        int n = emit(test_result_object(r, keep, keep_agents), out, cap);
        if (n >= 0 || (keep == 0 && keep_agents == 0)) {
            return n;
        }
        /* The escaped names did not fit: leave the last agent out first, then the last pipeline. */
        if (keep_agents > 0) {
            keep_agents--;
        } else {
            keep--;
        }
    }
}
