/* See ma_ha_test_core.h. Pure: no logging, no IDF call, no secret. */
#include "ma_ha_test_core.h"

#include <stdio.h>
#include <string.h>

#include "cJSON.h"

ma_ha_cause_t ma_ha_test_precheck(const char *url, bool token_given, bool token_stored)
{
    if (url == NULL || url[0] == '\0' || !ma_ha_url_validate(url, NULL)) {
        return MA_HA_CAUSE_URL_INVALID;
    }
    if (!token_given && !token_stored) {
        return MA_HA_CAUSE_NO_TOKEN;
    }
    return MA_HA_CAUSE_OK;
}

int ma_ha_test_api_url(const ma_ha_url_t *base, char *out, size_t cap)
{
    if (base == NULL || out == NULL || cap == 0) {
        return -1;
    }
    int n;
    if (base->port != 0) {
        n = snprintf(out, cap, "%s://%s:%u/api/", base->tls ? "https" : "http", base->host,
                     (unsigned)base->port);
    } else {
        n = snprintf(out, cap, "%s://%s/api/", base->tls ? "https" : "http", base->host);
    }
    if (n < 0 || (size_t)n >= cap) {
        out[0] = '\0';
        return -1;
    }
    return n;
}

bool ma_ha_test_body_is_api_root(const char *body, size_t len)
{
    if (body == NULL || len == 0 || len > 1024) {
        return false;
    }
    cJSON *root = cJSON_ParseWithLength(body, len);
    bool ok = false;
    if (cJSON_IsObject(root)) {
        const cJSON *m = cJSON_GetObjectItemCaseSensitive(root, "message");
        ok = cJSON_IsString(m) && m->valuestring != NULL && strcmp(m->valuestring, "API running.") == 0;
    }
    cJSON_Delete(root);
    return ok;
}

void ma_ha_test_init(ma_ha_test_t *t, uint32_t now_ms)
{
    if (t == NULL) {
        return;
    }
    memset(t, 0, sizeof(*t));
    t->phase = MA_HA_TEST_PH_PREFLIGHT;
    t->start_ms = now_ms;
    t->result.state = MA_HA_TEST_RUNNING;
}

static void finish(ma_ha_test_t *t, const ma_ha_cause_in_t *in, ma_ha_test_output_t *out)
{
    ma_ha_cause_t cause = ma_ha_cause_from(in);
    t->result.cause = cause;
    t->result.ok = (cause == MA_HA_CAUSE_OK || cause == MA_HA_CAUSE_NO_PIPELINE);
    t->result.http_status = in->http_status;
    t->result.state = MA_HA_TEST_DONE;
    t->phase = MA_HA_TEST_PH_DONE;
    out->act = MA_HA_TEST_ACT_DONE;
    out->result = &t->result;
}

/* An answer that is not what Home Assistant would say. */
static void finish_not_ha(ma_ha_test_t *t, ma_ha_test_output_t *out)
{
    ma_ha_cause_in_t in;
    memset(&in, 0, sizeof(in));
    in.stage = MA_HA_STAGE_HTTP;
    in.http_status = t->result.http_status;
    finish(t, &in, out);
}

static void finish_auth_invalid(ma_ha_test_t *t, ma_ha_test_output_t *out)
{
    ma_ha_cause_in_t in;
    memset(&in, 0, sizeof(in));
    in.stage = MA_HA_STAGE_AUTH;
    in.auth_result = MA_HA_AUTH_INVALID;
    in.http_status = t->result.http_status;
    finish(t, &in, out);
}

static void send_next(ma_ha_test_output_t *out, ma_ha_test_send_t kind, uint32_t id)
{
    out->act = MA_HA_TEST_ACT_SEND;
    out->send_kind = kind;
    out->send_id = id;
}

/* result.is_admin of the auth/current_user answer; false when absent or malformed. */
static bool current_user_is_admin(const char *text, size_t len)
{
    cJSON *root = cJSON_ParseWithLength(text, len);
    bool admin = false;
    if (cJSON_IsObject(root)) {
        const cJSON *res = cJSON_GetObjectItemCaseSensitive(root, "result");
        if (cJSON_IsObject(res)) {
            admin = cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(res, "is_admin"));
        }
    }
    cJSON_Delete(root);
    return admin;
}

static void on_preflight(ma_ha_test_t *t, const ma_ha_test_input_t *in, ma_ha_test_output_t *out)
{
    ma_ha_cause_in_t ci;
    memset(&ci, 0, sizeof(ci));
    ci.stage = MA_HA_STAGE_HTTP;
    ci.http_status = in->status;
    ci.ha_api_root = in->api_root ? 1 : 0;
    t->result.http_status = in->status;
    if (ma_ha_cause_from(&ci) == MA_HA_CAUSE_OK) {
        /* The API root answered: the WebSocket is opened only now (never after a 3xx). */
        t->phase = MA_HA_TEST_PH_WAIT_AUTH_REQUIRED;
        out->act = MA_HA_TEST_ACT_OPEN_WS;
        return;
    }
    finish(t, &ci, out);
}

static void on_transport(ma_ha_test_t *t, const ma_ha_test_input_t *in, ma_ha_test_output_t *out)
{
    ma_ha_cause_in_t ci;
    memset(&ci, 0, sizeof(ci));
    if (in->transport != NULL) {
        ci = *in->transport;
    }
    /* A handshake status from the WebSocket upgrade is an HTTP answer; anything else is the
     * connection itself failing. */
    ci.stage = ci.http_status != 0 ? MA_HA_STAGE_HTTP : MA_HA_STAGE_CONNECT;
    finish(t, &ci, out);
}

static void on_text(ma_ha_test_t *t, const ma_ha_test_input_t *in, ma_ha_test_output_t *out)
{
    if (t->phase == MA_HA_TEST_PH_PREFLIGHT) {
        return;   /* no WebSocket exists yet */
    }
    if (ma_ha_parse(in->text, in->len, &t->msg) != 0) {
        finish_not_ha(t, out);   /* it does not speak the Home Assistant protocol */
        return;
    }
    const ma_ha_msg_t *m = &t->msg;
    switch (t->phase) {
    case MA_HA_TEST_PH_WAIT_AUTH_REQUIRED:
        if (m->kind == MA_HA_MSG_AUTH_REQUIRED) {
            t->phase = MA_HA_TEST_PH_WAIT_AUTH_OK;
            send_next(out, MA_HA_TEST_SEND_AUTH, 0);
        } else if (m->kind == MA_HA_MSG_AUTH_INVALID) {
            finish_auth_invalid(t, out);
        } else {
            finish_not_ha(t, out);
        }
        break;
    case MA_HA_TEST_PH_WAIT_AUTH_OK:
        if (m->kind == MA_HA_MSG_AUTH_OK) {
            memcpy(t->result.ha_version, m->ha_version, sizeof(t->result.ha_version));
            t->phase = MA_HA_TEST_PH_WAIT_USER;
            send_next(out, MA_HA_TEST_SEND_CURRENT_USER, MA_HA_TEST_ID_USER);
        } else if (m->kind == MA_HA_MSG_AUTH_INVALID) {
            finish_auth_invalid(t, out);
        } else {
            finish_not_ha(t, out);
        }
        break;
    case MA_HA_TEST_PH_WAIT_USER:
        if (m->kind == MA_HA_MSG_RESULT && m->id == MA_HA_TEST_ID_USER) {
            /* An admin token is a warning, never a refusal (D-17): carry on to the list. A failed
             * or odd current_user answer reads as non-admin. */
            t->result.admin = m->success && current_user_is_admin(in->text, in->len);
            t->phase = MA_HA_TEST_PH_WAIT_LIST;
            send_next(out, MA_HA_TEST_SEND_PIPELINE_LIST, MA_HA_TEST_ID_LIST);
        }
        break;
    case MA_HA_TEST_PH_WAIT_LIST:
        if (m->kind == MA_HA_MSG_RESULT && m->id == MA_HA_TEST_ID_LIST) {
            if (ma_ha_parse_pipeline_list(in->text, in->len, &t->result.list) != 0) {
                finish_not_ha(t, out);
                return;
            }
            ma_ha_cause_in_t ci;
            memset(&ci, 0, sizeof(ci));
            ci.stage = t->result.list.count == 0 ? MA_HA_STAGE_NO_PIPELINE : MA_HA_STAGE_DONE;
            ci.http_status = t->result.http_status;
            finish(t, &ci, out);
        }
        break;
    default:
        break;
    }
}

void ma_ha_test_step(ma_ha_test_t *t, const ma_ha_test_input_t *in, ma_ha_test_output_t *out)
{
    if (out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    out->act = MA_HA_TEST_ACT_NONE;
    if (t == NULL || in == NULL || t->phase == MA_HA_TEST_PH_DONE) {
        return;
    }
    /* The budget covers the whole run; unsigned subtraction survives a wrapped clock. */
    if ((uint32_t)(in->now_ms - t->start_ms) > MA_HA_TEST_BUDGET_MS) {
        ma_ha_cause_in_t ci;
        memset(&ci, 0, sizeof(ci));
        ci.stage = MA_HA_STAGE_TIMEOUT;
        ci.http_status = t->result.http_status;
        finish(t, &ci, out);
        return;
    }
    switch (in->kind) {
    case MA_HA_TEST_IN_PREFLIGHT:
        if (t->phase == MA_HA_TEST_PH_PREFLIGHT) {
            on_preflight(t, in, out);
        }
        break;
    case MA_HA_TEST_IN_TRANSPORT:
        on_transport(t, in, out);
        break;
    case MA_HA_TEST_IN_WS_TEXT:
        on_text(t, in, out);
        break;
    case MA_HA_TEST_IN_TICK:
        break;
    }
}
