/*
 * ma_ha_proto: JSON builders, the bounded HA message parser and the audio frames.
 * Pure C over cJSON. No IDF header, no logging: the token must never reach a log (T-02-03).
 */
#include "ma_ha_proto.h"

#include <limits.h>
#include <string.h>

#include "cJSON.h"

/* ---- builders -------------------------------------------------------------------------- */

/* Print `obj` into the caller's buffer and free it. cJSON asks for some spare room after a
 * number even in a preallocated buffer, so a buffer less than about 30 bytes larger than the
 * message can answer -1. */
static int print_obj(cJSON *obj, char *out, size_t cap)
{
    int rc = -1;
    if (obj != NULL && out != NULL && cap >= 2 && cap <= (size_t)INT_MAX) {
        out[0] = '\0';
        if (cJSON_PrintPreallocated(obj, out, (int)cap, 0)) {
            rc = (int)strlen(out);
        } else {
            out[0] = '\0';
        }
    }
    cJSON_Delete(obj);
    return rc;
}

/* {"id":N,"type":"<type>"}; NULL when out of memory. */
static cJSON *msg_new(uint32_t id, const char *type)
{
    cJSON *obj = cJSON_CreateObject();
    if (obj == NULL) {
        return NULL;
    }
    if (cJSON_AddNumberToObject(obj, "id", (double)id) == NULL ||
        cJSON_AddStringToObject(obj, "type", type) == NULL) {
        cJSON_Delete(obj);
        return NULL;
    }
    return obj;
}

static bool has_text(const char *s)
{
    return s != NULL && s[0] != '\0';
}

int ma_ha_build_auth(char *out, size_t cap, const char *token)
{
    if (!has_text(token)) {
        return -1;
    }
    cJSON *obj = cJSON_CreateObject();
    if (obj == NULL || cJSON_AddStringToObject(obj, "type", "auth") == NULL ||
        cJSON_AddStringToObject(obj, "access_token", token) == NULL) {
        cJSON_Delete(obj);
        return -1;
    }
    return print_obj(obj, out, cap);
}

int ma_ha_build_current_user(char *out, size_t cap, uint32_t id)
{
    return print_obj(msg_new(id, "auth/current_user"), out, cap);
}

int ma_ha_build_pipeline_list(char *out, size_t cap, uint32_t id)
{
    return print_obj(msg_new(id, "assist_pipeline/pipeline/list"), out, cap);
}

int ma_ha_build_agent_list(char *out, size_t cap, uint32_t id, const char *language_or_null)
{
    cJSON *obj = msg_new(id, "conversation/agent/list");
    if (obj == NULL ||
        (has_text(language_or_null) && cJSON_AddStringToObject(obj, "language", language_or_null) == NULL)) {
        cJSON_Delete(obj);
        return -1;
    }
    return print_obj(obj, out, cap);
}

int ma_ha_build_ping(char *out, size_t cap, uint32_t id)
{
    return print_obj(msg_new(id, "ping"), out, cap);
}

int ma_ha_build_unsubscribe(char *out, size_t cap, uint32_t id, uint32_t subscription_id)
{
    cJSON *obj = msg_new(id, "unsubscribe_events");
    if (obj == NULL || cJSON_AddNumberToObject(obj, "subscription", (double)subscription_id) == NULL) {
        cJSON_Delete(obj);
        return -1;
    }
    return print_obj(obj, out, cap);
}

int ma_ha_build_run_stt(char *out, size_t cap, uint32_t id, const char *pipeline_or_null,
                        uint32_t sample_rate, uint32_t timeout_s)
{
    cJSON *obj = msg_new(id, "assist_pipeline/run");
    cJSON *input = cJSON_CreateObject();
    if (obj == NULL || input == NULL ||
        (has_text(pipeline_or_null) && cJSON_AddStringToObject(obj, "pipeline", pipeline_or_null) == NULL) ||
        cJSON_AddStringToObject(obj, "start_stage", "stt") == NULL ||
        cJSON_AddStringToObject(obj, "end_stage", "stt") == NULL ||
        cJSON_AddNumberToObject(input, "sample_rate", (double)sample_rate) == NULL) {
        cJSON_Delete(input);
        cJSON_Delete(obj);
        return -1;
    }
    cJSON_AddItemToObject(obj, "input", input);   /* the object owns input from here */
    if (cJSON_AddNumberToObject(obj, "timeout", (double)timeout_s) == NULL) {
        cJSON_Delete(obj);
        return -1;
    }
    return print_obj(obj, out, cap);
}

int ma_ha_build_conversation(char *out, size_t cap, uint32_t id, const char *text,
                             const char *language_or_null, const char *agent_id_or_null,
                             const char *conversation_id_or_null, const char *satellite_id_or_null)
{
    if (text == NULL) {
        return -1;
    }
    cJSON *obj = msg_new(id, "conversation/process");
    if (obj == NULL || cJSON_AddStringToObject(obj, "text", text) == NULL ||
        (has_text(language_or_null) && cJSON_AddStringToObject(obj, "language", language_or_null) == NULL) ||
        (has_text(agent_id_or_null) && cJSON_AddStringToObject(obj, "agent_id", agent_id_or_null) == NULL) ||
        (has_text(conversation_id_or_null) &&
         cJSON_AddStringToObject(obj, "conversation_id", conversation_id_or_null) == NULL) ||
        (has_text(satellite_id_or_null) &&
         cJSON_AddStringToObject(obj, "satellite_id", satellite_id_or_null) == NULL)) {
        cJSON_Delete(obj);
        return -1;
    }
    return print_obj(obj, out, cap);
}

int ma_ha_build_run_tts(char *out, size_t cap, uint32_t id, const char *pipeline_or_null,
                        const char *text, uint32_t timeout_s)
{
    if (text == NULL) {
        return -1;
    }
    cJSON *obj = msg_new(id, "assist_pipeline/run");
    cJSON *input = cJSON_CreateObject();
    if (obj == NULL || input == NULL ||
        (has_text(pipeline_or_null) && cJSON_AddStringToObject(obj, "pipeline", pipeline_or_null) == NULL) ||
        cJSON_AddStringToObject(obj, "start_stage", "tts") == NULL ||
        cJSON_AddStringToObject(obj, "end_stage", "tts") == NULL ||
        cJSON_AddStringToObject(input, "text", text) == NULL) {
        cJSON_Delete(input);
        cJSON_Delete(obj);
        return -1;
    }
    cJSON_AddItemToObject(obj, "input", input);
    if (cJSON_AddNumberToObject(obj, "timeout", (double)timeout_s) == NULL) {
        cJSON_Delete(obj);
        return -1;
    }
    return print_obj(obj, out, cap);
}

/* ---- parsing helpers ------------------------------------------------------------------- */

static const cJSON *field(const cJSON *obj, const char *name)
{
    return cJSON_IsObject(obj) ? cJSON_GetObjectItemCaseSensitive(obj, name) : NULL;
}

static const char *str_of(const cJSON *item)
{
    return (cJSON_IsString(item) && item->valuestring != NULL) ? item->valuestring : NULL;
}

/* An id or a url: the whole string or nothing. */
static bool copy_whole(char *dst, size_t cap, const char *src)
{
    const size_t n = strlen(src);
    if (n >= cap) {
        return false;
    }
    memcpy(dst, src, n + 1);
    return true;
}

/* Short descriptive strings: cut when too long. */
static void copy_cut(char *dst, size_t cap, const char *src)
{
    size_t n = strlen(src);
    if (n >= cap) {
        n = cap - 1;
    }
    memcpy(dst, src, n);
    dst[n] = '\0';
}

/* Free text: cut at a UTF-8 character boundary. Returns true when it was cut. */
static bool copy_text(char *dst, size_t cap, const char *src)
{
    size_t n = strlen(src);
    const bool cut = n >= cap;
    if (cut) {
        n = cap - 1;
        while (n > 0 && ((unsigned char)src[n] & 0xC0) == 0x80) {
            n--;   /* src[n] would start in the middle of a character */
        }
    }
    memcpy(dst, src, n);
    dst[n] = '\0';
    return cut;
}

static bool uint_of(const cJSON *item, uint32_t *out)
{
    if (!cJSON_IsNumber(item)) {
        return false;
    }
    const double v = item->valuedouble;
    if (!(v >= 0.0 && v <= 4294967295.0) || v != (double)(uint32_t)v) {
        return false;
    }
    *out = (uint32_t)v;
    return true;
}

/* ---- helper, subscription and template builders (D-20 to D-22, PRES-02) ---------------------- */

static bool call_allowed(const char *domain, const char *service, const char *entity_id, bool has_value)
{
    if (strcmp(domain, "input_text") == 0 && strcmp(service, "set_value") == 0) {
        return has_value && strcmp(entity_id, MA_HA_ANSWER_ENTITY) == 0;
    }
    if (strcmp(domain, "input_boolean") == 0 &&
        (strcmp(service, "turn_on") == 0 || strcmp(service, "turn_off") == 0)) {
        return !has_value;
    }
    return false;
}

int ma_ha_build_call_service(char *out, size_t cap, uint32_t id, const char *domain, const char *service,
                             const char *entity_id, const char *value_or_null)
{
    if (!has_text(domain) || !has_text(service) || !has_text(entity_id) ||
        !ma_ha_entity_id_valid(entity_id, &domain, 1) ||
        !call_allowed(domain, service, entity_id, value_or_null != NULL)) {
        return -1;
    }
    cJSON *obj = msg_new(id, "call_service");
    cJSON *target = cJSON_CreateObject();
    if (obj == NULL || target == NULL || cJSON_AddStringToObject(obj, "domain", domain) == NULL ||
        cJSON_AddStringToObject(obj, "service", service) == NULL ||
        cJSON_AddStringToObject(target, "entity_id", entity_id) == NULL) {
        cJSON_Delete(target);
        cJSON_Delete(obj);
        return -1;
    }
    cJSON_AddItemToObject(obj, "target", target);   /* the object owns target from here */
    if (value_or_null != NULL) {
        char value[MA_HA_INPUT_TEXT_MAX + 1];
        (void)copy_text(value, sizeof value, value_or_null);   /* UTF-8 safe cut */
        cJSON *data = cJSON_CreateObject();
        if (data == NULL || cJSON_AddStringToObject(data, "value", value) == NULL) {
            cJSON_Delete(data);
            cJSON_Delete(obj);
            return -1;
        }
        cJSON_AddItemToObject(obj, "service_data", data);
    }
    return print_obj(obj, out, cap);
}

int ma_ha_build_subscribe_entities(char *out, size_t cap, uint32_t id, const char *const *entity_ids,
                                   size_t n)
{
    if (entity_ids == NULL || n == 0 || n > MA_HA_SUB_ENTITIES_MAX) {
        return -1;
    }
    for (size_t i = 0; i < n; i++) {
        if (!ma_ha_entity_id_valid(entity_ids[i], NULL, 0)) {
            return -1;
        }
    }
    cJSON *obj = msg_new(id, "subscribe_entities");
    cJSON *list = cJSON_CreateStringArray(entity_ids, (int)n);
    if (obj == NULL || list == NULL) {
        cJSON_Delete(list);
        cJSON_Delete(obj);
        return -1;
    }
    cJSON_AddItemToObject(obj, "entity_ids", list);
    return print_obj(obj, out, cap);
}

bool ma_ha_sat_name_valid(const char *name)
{
    if (name == NULL) {
        return false;
    }
    size_t n = 0;
    for (; name[n] != '\0'; n++) {
        const char ch = name[n];
        const bool ok = (ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9') ||
                        ch == ' ' || ch == '_' || ch == '-';
        if (!ok || n >= MA_HA_SAT_NAME_MAX) {
            return false;
        }
    }
    return n >= 1;
}

int ma_ha_build_render_template(char *out, size_t cap, uint32_t id, const char *device_name)
{
    if (!ma_ha_sat_name_valid(device_name)) {
        return -1;
    }
    static const char tmpl[] = MA_HA_SAT_TEMPLATE;
    const char *slot = strstr(tmpl, MA_HA_SAT_NAME_SLOT);
    if (slot == NULL) {
        return -1;
    }
    char text[sizeof tmpl + MA_HA_SAT_NAME_MAX];
    const size_t head = (size_t)(slot - tmpl);
    const size_t name_len = strlen(device_name);
    memcpy(text, tmpl, head);
    memcpy(text + head, device_name, name_len);
    strcpy(text + head + name_len, slot + strlen(MA_HA_SAT_NAME_SLOT));
    cJSON *obj = msg_new(id, "render_template");
    if (obj == NULL || cJSON_AddStringToObject(obj, "template", text) == NULL ||
        cJSON_AddNumberToObject(obj, "timeout", 5) == NULL) {
        cJSON_Delete(obj);
        return -1;
    }
    return print_obj(obj, out, cap);
}

static bool only_space_after(const char *p, const char *end)
{
    for (; p < end; p++) {
        if (*p != ' ' && *p != '\t' && *p != '\r' && *p != '\n') {
            return false;
        }
    }
    return true;
}

/* Parse json[0..len) into a cJSON tree, or NULL. Sets *err to the MA_HA_ERR_* code. */
static cJSON *json_open(const char *json, size_t len, int *err)
{
    if (json == NULL) {
        *err = MA_HA_ERR_PARSE;
        return NULL;
    }
    if (len == 0 || len > MA_HA_JSON_MAX) {
        *err = MA_HA_ERR_RANGE;
        return NULL;
    }
    const char *end = NULL;
    cJSON *root = cJSON_ParseWithLengthOpts(json, len, &end, 0);
    if (root == NULL || !cJSON_IsObject(root) || end == NULL || end < json || end > json + len ||
        !only_space_after(end, json + len)) {
        cJSON_Delete(root);
        *err = MA_HA_ERR_PARSE;
        return NULL;
    }
    return root;
}

static ma_ha_event_kind_t event_kind(const char *type)
{
    static const struct {
        const char *name;
        ma_ha_event_kind_t kind;
    } table[] = {
        {"run-start", MA_HA_EV_RUN_START},       {"stt-start", MA_HA_EV_STT_START},
        {"stt-vad-start", MA_HA_EV_STT_VAD_START}, {"stt-vad-end", MA_HA_EV_STT_VAD_END},
        {"stt-end", MA_HA_EV_STT_END},           {"intent-start", MA_HA_EV_INTENT_OTHER},
        {"intent-progress", MA_HA_EV_INTENT_OTHER}, {"intent-end", MA_HA_EV_INTENT_OTHER},
        {"tts-start", MA_HA_EV_TTS_START},       {"tts-end", MA_HA_EV_TTS_END},
        {"run-end", MA_HA_EV_RUN_END},           {"error", MA_HA_EV_ERROR},
    };
    for (size_t i = 0; i < sizeof table / sizeof table[0]; i++) {
        if (strcmp(type, table[i].name) == 0) {
            return table[i].kind;
        }
    }
    return MA_HA_EV_OTHER;
}

static int parse_event(const cJSON *event, ma_ha_msg_t *out)
{
    const char *type = str_of(field(event, "type"));
    if (type == NULL) {
        /* subscribe_entities and render_template events carry no "type": they are told apart by
         * their keys (the live shapes of plan 04-01). */
        if (cJSON_IsObject(field(event, "a")) || cJSON_IsObject(field(event, "c")) ||
            cJSON_IsArray(field(event, "r"))) {
            out->event = MA_HA_EV_ENTITIES;
            return 0;
        }
        if (field(event, "result") != NULL || field(event, "error") != NULL) {
            out->event = MA_HA_EV_TEMPLATE;
            return 0;
        }
        return MA_HA_ERR_PARSE;
    }
    out->event = event_kind(type);
    const cJSON *data = field(event, "data");   /* may be null */

    switch (out->event) {
    case MA_HA_EV_RUN_START: {
        const cJSON *h = field(field(data, "runner_data"), "stt_binary_handler_id");
        if (cJSON_IsNumber(h)) {
            const double v = h->valuedouble;
            if (!(v >= 1.0 && v <= 255.0) || v != (double)(int)v) {
                return MA_HA_ERR_PARSE;
            }
            out->handler_id = (uint8_t)(int)v;
        } else if (h != NULL && !cJSON_IsNull(h)) {
            return MA_HA_ERR_PARSE;   /* a string, bool, object... */
        }
        break;   /* null or absent: the TTS-only run has no STT handler */
    }
    case MA_HA_EV_STT_END: {
        const char *text = str_of(field(field(data, "stt_output"), "text"));
        if (text == NULL) {
            return MA_HA_ERR_PARSE;
        }
        out->text_truncated = copy_text(out->text, sizeof out->text, text);
        break;
    }
    case MA_HA_EV_TTS_END: {
        const cJSON *tts = field(data, "tts_output");
        const char *url = str_of(field(tts, "url"));
        const char *mime = str_of(field(tts, "mime_type"));
        if (url == NULL) {
            return MA_HA_ERR_PARSE;
        }
        if (!copy_whole(out->url, sizeof out->url, url)) {
            return MA_HA_ERR_FIELD;
        }
        if (mime != NULL) {
            copy_cut(out->mime, sizeof out->mime, mime);
        }
        break;
    }
    case MA_HA_EV_ERROR: {
        const char *code = str_of(field(data, "code"));
        if (code != NULL) {
            copy_cut(out->error_code, sizeof out->error_code, code);
        }
        break;
    }
    default:
        break;
    }
    return 0;
}

int ma_ha_parse(const char *json, size_t len, ma_ha_msg_t *out)
{
    if (out == NULL) {
        return MA_HA_ERR_PARSE;
    }
    memset(out, 0, sizeof *out);
    int rc = 0;
    cJSON *root = json_open(json, len, &rc);
    if (root == NULL) {
        return rc;
    }
    const char *type = str_of(field(root, "type"));
    if (type == NULL) {
        cJSON_Delete(root);
        return MA_HA_ERR_PARSE;
    }

    if (strcmp(type, "auth_required") == 0) {
        out->kind = MA_HA_MSG_AUTH_REQUIRED;
    } else if (strcmp(type, "auth_ok") == 0) {
        out->kind = MA_HA_MSG_AUTH_OK;
        const char *version = str_of(field(root, "ha_version"));
        if (version != NULL) {
            copy_cut(out->ha_version, sizeof out->ha_version, version);
        }
    } else if (strcmp(type, "auth_invalid") == 0) {
        out->kind = MA_HA_MSG_AUTH_INVALID;
    } else if (strcmp(type, "result") == 0 || strcmp(type, "event") == 0 || strcmp(type, "pong") == 0) {
        out->kind = type[0] == 'r' ? MA_HA_MSG_RESULT : type[0] == 'e' ? MA_HA_MSG_EVENT : MA_HA_MSG_PONG;
        if (!uint_of(field(root, "id"), &out->id)) {
            rc = MA_HA_ERR_PARSE;
        } else if (out->kind == MA_HA_MSG_RESULT) {
            const cJSON *success = field(root, "success");
            if (!cJSON_IsBool(success)) {
                rc = MA_HA_ERR_PARSE;
            } else {
                out->success = cJSON_IsTrue(success);
                const char *code = str_of(field(field(root, "error"), "code"));
                if (code != NULL) {
                    copy_cut(out->error_code, sizeof out->error_code, code);
                }
            }
        } else if (out->kind == MA_HA_MSG_EVENT) {
            const cJSON *event = field(root, "event");
            rc = cJSON_IsObject(event) ? parse_event(event, out) : MA_HA_ERR_PARSE;
        }
    } else {
        out->kind = MA_HA_MSG_UNKNOWN;
    }
    cJSON_Delete(root);
    if (rc != 0) {
        memset(out, 0, sizeof *out);
    }
    return rc;
}

/* The result object: root["result"] when root is a result message, else root itself. */
static int result_object(const cJSON *root, const cJSON **res)
{
    const char *type = str_of(field(root, "type"));
    if (type != NULL && strcmp(type, "result") == 0) {
        const cJSON *success = field(root, "success");
        if (!cJSON_IsBool(success)) {
            return MA_HA_ERR_PARSE;
        }
        if (!cJSON_IsTrue(success)) {
            return MA_HA_ERR_FAILED;
        }
        *res = field(root, "result");
    } else {
        *res = root;
    }
    return cJSON_IsObject(*res) ? 0 : MA_HA_ERR_PARSE;
}

int ma_ha_parse_conversation(const char *json, size_t len, ma_conv_result_t *out)
{
    if (out == NULL) {
        return MA_HA_ERR_PARSE;
    }
    memset(out, 0, sizeof *out);
    int rc = 0;
    cJSON *root = json_open(json, len, &rc);
    if (root == NULL) {
        return rc;
    }
    const cJSON *res = NULL;
    rc = result_object(root, &res);
    if (rc == 0) {
        const cJSON *response = field(res, "response");
        if (!cJSON_IsObject(response)) {
            rc = MA_HA_ERR_PARSE;
        } else {
            const char *rtype = str_of(field(response, "response_type"));
            const char *code = str_of(field(field(response, "data"), "code"));
            const char *speech = str_of(field(field(field(response, "speech"), "plain"), "speech"));
            const char *cid = str_of(field(res, "conversation_id"));
            if (rtype != NULL) {
                copy_cut(out->response_type, sizeof out->response_type, rtype);
            }
            if (code != NULL) {
                copy_cut(out->code, sizeof out->code, code);
            }
            if (speech != NULL) {
                out->speech_truncated = copy_text(out->speech, sizeof out->speech, speech);
            }
            if (cid != NULL && !copy_whole(out->conversation_id, sizeof out->conversation_id, cid)) {
                rc = MA_HA_ERR_FIELD;
            }
        }
    }
    cJSON_Delete(root);
    if (rc != 0) {
        memset(out, 0, sizeof *out);
    }
    return rc;
}

static bool pipeline_entry(const cJSON *item, ma_ha_pipeline_t *out)
{
    const struct {
        const char *key;
        char *dst;
        size_t cap;
        bool required;
    } map[] = {
        {"id", out->id, sizeof out->id, true},
        {"name", out->name, sizeof out->name, false},
        {"language", out->language, sizeof out->language, false},
        {"conversation_engine", out->conversation_engine, sizeof out->conversation_engine, false},
        {"conversation_language", out->conversation_language, sizeof out->conversation_language, false},
    };
    if (!cJSON_IsObject(item)) {
        return false;
    }
    memset(out, 0, sizeof *out);
    for (size_t i = 0; i < sizeof map / sizeof map[0]; i++) {
        const char *v = str_of(field(item, map[i].key));
        if (v == NULL) {
            if (map[i].required) {
                return false;
            }
        } else if (!copy_whole(map[i].dst, map[i].cap, v)) {
            return false;   /* too long: drop the entry rather than cut it into a wrong id */
        }
    }
    return out->id[0] != '\0';
}

int ma_ha_parse_pipeline_list(const char *json, size_t len, ma_ha_pipeline_list_t *out)
{
    if (out == NULL) {
        return MA_HA_ERR_PARSE;
    }
    memset(out, 0, sizeof *out);
    int rc = 0;
    cJSON *root = json_open(json, len, &rc);
    if (root == NULL) {
        return rc;
    }
    const cJSON *res = NULL;
    rc = result_object(root, &res);
    if (rc == 0) {
        const cJSON *list = field(res, "pipelines");
        const char *preferred = str_of(field(res, "preferred_pipeline"));
        if (!cJSON_IsArray(list)) {
            rc = MA_HA_ERR_PARSE;
        } else {
            const cJSON *item;
            cJSON_ArrayForEach(item, list) {
                if (out->count >= MA_HA_PIPELINES_MAX) {
                    out->dropped++;
                } else if (pipeline_entry(item, &out->pipelines[out->count])) {
                    out->count++;
                } else {
                    memset(&out->pipelines[out->count], 0, sizeof out->pipelines[0]);   /* no half entry */
                    out->dropped++;
                }
            }
            if (preferred != NULL) {
                (void)copy_whole(out->preferred, sizeof out->preferred, preferred);   /* too long: stays "" */
            }
        }
    }
    cJSON_Delete(root);
    if (rc != 0) {
        memset(out, 0, sizeof *out);
    }
    return rc;
}

/* One agents[] entry. False: drop it (not an object, no usable id, or the built-in agent). */
static bool agent_entry(const cJSON *item, ma_ha_agent_t *out)
{
    if (!cJSON_IsObject(item)) {
        return false;
    }
    const char *id = str_of(field(item, "id"));
    const char *name = str_of(field(item, "name"));
    memset(out, 0, sizeof *out);
    if (id == NULL || id[0] == '\0' || strcmp(id, MA_HA_BUILTIN_AGENT) == 0 ||
        !copy_whole(out->id, sizeof out->id, id)) {
        memset(out, 0, sizeof *out);
        return false;   /* too long: drop the entry rather than cut it into a wrong id */
    }
    if (name != NULL) {
        (void)copy_text(out->name, sizeof out->name, name);
    }
    return true;
}

int ma_ha_parse_agent_list(const char *json, size_t len, ma_ha_agent_list_t *out)
{
    if (out == NULL) {
        return MA_HA_ERR_PARSE;
    }
    memset(out, 0, sizeof *out);
    int rc = 0;
    cJSON *root = json_open(json, len, &rc);
    if (root == NULL) {
        return rc;
    }
    const cJSON *res = NULL;
    rc = result_object(root, &res);
    if (rc == 0) {
        const cJSON *list = field(res, "agents");
        if (!cJSON_IsArray(list)) {
            rc = MA_HA_ERR_PARSE;
        } else {
            const cJSON *item;
            cJSON_ArrayForEach(item, list) {
                ma_ha_agent_t a;
                if (!agent_entry(item, &a)) {
                    continue;
                }
                if (out->count >= MA_HA_AGENTS_MAX) {
                    out->truncated = true;   /* a usable ninth agent: never overwrite */
                } else {
                    out->agents[out->count++] = a;
                }
            }
        }
    }
    cJSON_Delete(root);
    if (rc != 0) {
        memset(out, 0, sizeof *out);
    }
    return rc;
}

/* ---- entity and template events ------------------------------------------------------- */

static int entity_report(const char *id, const char *state, bool initial, bool removed,
                         ma_ha_entity_cb_t cb, void *ctx)
{
    if (id == NULL || strlen(id) >= MA_HA_ENTITY_ID_CAP) {
        return 0;   /* an id that does not fit is not one the device asked for */
    }
    char st[MA_HA_STATE_MAX];
    (void)copy_text(st, sizeof st, state);
    cb(ctx, id, st, initial, removed);
    return 1;
}

int ma_ha_parse_entities_event(const char *json, size_t len, ma_ha_entity_cb_t cb, void *ctx)
{
    if (cb == NULL) {
        return MA_HA_ERR_PARSE;
    }
    int rc = 0;
    cJSON *root = json_open(json, len, &rc);
    if (root == NULL) {
        return rc;
    }
    const cJSON *event = field(root, "event");
    int count = 0;
    if (!cJSON_IsObject(event)) {
        rc = MA_HA_ERR_PARSE;
    } else {
        const cJSON *item;
        const cJSON *snapshot = field(event, "a");
        const cJSON *changes = field(event, "c");
        const cJSON *removed = field(event, "r");
        if (cJSON_IsObject(snapshot)) {
            cJSON_ArrayForEach(item, snapshot) {
                const char *state = str_of(field(item, "s"));
                if (state != NULL) {
                    count += entity_report(item->string, state, true, false, cb, ctx);
                }
            }
        }
        if (cJSON_IsObject(changes)) {
            cJSON_ArrayForEach(item, changes) {
                /* "+" carries what changed; a change without "s" is attributes only. */
                const char *state = str_of(field(field(item, "+"), "s"));
                if (state != NULL) {
                    count += entity_report(item->string, state, false, false, cb, ctx);
                }
            }
        }
        if (cJSON_IsArray(removed)) {
            cJSON_ArrayForEach(item, removed) {
                count += entity_report(str_of(item), "", false, true, cb, ctx);
            }
        }
        if (!cJSON_IsObject(snapshot) && !cJSON_IsObject(changes) && !cJSON_IsArray(removed)) {
            rc = MA_HA_ERR_PARSE;
        }
    }
    cJSON_Delete(root);
    return rc != 0 ? rc : count;
}

int ma_ha_parse_template_event(const char *json, size_t len, char *result, size_t cap)
{
    if (result == NULL || cap == 0) {
        return MA_HA_ERR_PARSE;
    }
    result[0] = '\0';
    int rc = 0;
    cJSON *root = json_open(json, len, &rc);
    if (root == NULL) {
        return rc;
    }
    const cJSON *event = field(root, "event");
    const cJSON *res = field(event, "result");
    if (!cJSON_IsObject(event)) {
        rc = MA_HA_ERR_PARSE;
    } else if (str_of(res) != NULL) {
        if (!copy_whole(result, cap, str_of(res))) {
            rc = MA_HA_ERR_FIELD;
        }
    } else if (res == NULL && field(event, "error") != NULL) {
        rc = MA_HA_ERR_FAILED;
    } else {
        rc = MA_HA_ERR_PARSE;
    }
    cJSON_Delete(root);
    return rc;
}

/* ---- audio frames ---------------------------------------------------------------------- */

size_t ma_ha_pcm_frame(uint8_t *out, size_t cap, uint8_t handler, const int16_t *pcm, size_t samples)
{
    if (out == NULL || (pcm == NULL && samples > 0) || samples > (SIZE_MAX - 1) / 2 ||
        cap < 1 + 2 * samples) {
        return 0;
    }
    out[0] = handler;
    for (size_t i = 0; i < samples; i++) {
        const uint16_t v = (uint16_t)pcm[i];
        out[1 + 2 * i] = (uint8_t)(v & 0xFF);       /* s16le whatever the host byte order */
        out[2 + 2 * i] = (uint8_t)(v >> 8);
    }
    return 1 + 2 * samples;
}

size_t ma_ha_end_frame(uint8_t *out, size_t cap, uint8_t handler)
{
    if (out == NULL || cap < 1) {
        return 0;
    }
    out[0] = handler;
    return 1;
}
