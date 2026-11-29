/* See ma_ha_link_core.h. Pure: no logging, no IDF call, no clock, no secret. */
#include "ma_ha_link_core.h"

#include <string.h>

/* ---- small helpers --------------------------------------------------------------------- */

static uint32_t elapsed(uint32_t now, uint32_t since)
{
    return now - since;   /* unsigned: wrap-safe */
}

static bool due(uint32_t now, uint32_t at)
{
    return (int32_t)(now - at) >= 0;
}

static uint32_t rand32(ma_ha_link_core_t *c)
{
    uint32_t x = c->rng;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    c->rng = x != 0 ? x : 0x9E3779B9u;
    return c->rng;
}

static ma_ha_link_out_t *emit(ma_ha_link_outs_t *outs, ma_ha_link_act_t act)
{
    if (outs->n >= MA_LINK_OUT_MAX) {
        /* Cannot happen: one input yields at most five outputs. Overwrite the last rather than
         * run off the array. */
        return &outs->o[MA_LINK_OUT_MAX - 1];
    }
    ma_ha_link_out_t *o = &outs->o[outs->n++];
    memset(o, 0, sizeof(*o));
    o->act = act;
    return o;
}

static void set_status(ma_ha_link_core_t *c, ma_ha_link_outs_t *outs, ma_ha_link_status_t s)
{
    if (c->status_set && c->status == s) {
        return;
    }
    c->status = s;
    c->status_set = true;
    emit(outs, MA_LINK_OUT_STATUS)->status = s;
}

static void pending_clear(ma_ha_link_core_t *c)
{
    memset(c->pending, 0, sizeof(c->pending));
}

static ma_ha_link_pending_t *pending_find(ma_ha_link_core_t *c, uint32_t id)
{
    if (id == 0) {
        return NULL;
    }
    for (size_t i = 0; i < MA_LINK_PENDING_MAX; i++) {
        if (c->pending[i].used && c->pending[i].id == id) {
            return &c->pending[i];
        }
    }
    return NULL;
}

static ma_ha_link_pending_t *pending_add(ma_ha_link_core_t *c, ma_ha_link_cmd_t kind, uint32_t *id_out)
{
    for (size_t i = 0; i < MA_LINK_PENDING_MAX; i++) {
        if (!c->pending[i].used) {
            if (c->next_id == 0) {
                c->next_id = 1;
            }
            c->pending[i].used = true;
            c->pending[i].kind = (uint8_t)kind;
            c->pending[i].id = c->next_id++;
            *id_out = c->pending[i].id;
            return &c->pending[i];
        }
    }
    return NULL;
}

static bool is_subscription(uint8_t kind)
{
    return kind == MA_LINK_CMD_RUN_STT || kind == MA_LINK_CMD_RUN_TTS;
}

static void enter_phase(ma_ha_link_core_t *c, ma_ha_link_phase_t p, uint32_t now)
{
    c->phase = p;
    c->phase_start_ms = now;
}

/* The agent cache is empty and nothing is awaited (the pending table is cleared by the caller or
 * entry by entry in agents_give_up). */
static void agents_forget(ma_ha_link_core_t *c)
{
    memset(&c->agents, 0, sizeof(c->agents));
    c->agents_ok = false;
    c->agents_wait = false;
    c->agents_id = 0;
}

/* The agent list will not come (silence for MA_LINK_AGENT_LIST_MS): free its slot and keep the
 * cache empty. The link is not touched: agents are an extra, never a reason to drop (D-09). */
static void agents_give_up(ma_ha_link_core_t *c)
{
    ma_ha_link_pending_t *p = pending_find(c, c->agents_id);
    if (p != NULL) {
        p->used = false;
    }
    agents_forget(c);
}

/* ---- session end and reconnect --------------------------------------------------------- */

/* The session is over: release the transport and forget everything it owned. */
static void session_end(ma_ha_link_core_t *c, ma_ha_link_outs_t *outs)
{
    if (c->phase == MA_LINK_PH_IDLE) {
        return;
    }
    emit(outs, MA_LINK_OUT_CLOSE_TRANSPORT);
    c->phase = MA_LINK_PH_IDLE;
    pending_clear(c);
    c->pipeline[0] = '\0';
    c->engine[0] = '\0';
    c->language[0] = '\0';
    agents_forget(c);
}

/* The session dropped (or was ended by us because it cannot continue): report HA_DOWN once and
 * schedule the next attempt with the backoff of ma_backoff_next_ms. */
static void drop(ma_ha_link_core_t *c, ma_ha_link_outs_t *outs, uint32_t now)
{
    if (c->phase == MA_LINK_PH_IDLE) {
        return;
    }
    session_end(c, outs);
    set_status(c, outs, MA_LINK_HA_DOWN);
    c->retry_at_ms = now + ma_backoff_next_ms(c->attempt, rand32(c));
    c->attempt++;
    c->retry_armed = true;
}

/* With no session: report why there is none, or open one. */
static void settle(ma_ha_link_core_t *c, ma_ha_link_outs_t *outs, uint32_t now)
{
    if (c->phase != MA_LINK_PH_IDLE) {
        return;
    }
    if (!c->configured) {
        set_status(c, outs, MA_LINK_UNCONFIGURED);
        return;
    }
    if (!c->wifi_up) {
        set_status(c, outs, MA_LINK_WIFI_DOWN);
        return;
    }
    if (c->auth_hold) {
        set_status(c, outs, MA_LINK_AUTH_FAILED);
        return;
    }
    if (c->paused) {
        return;
    }
    if (c->retry_armed && !due(now, c->retry_at_ms)) {
        return;
    }
    c->retry_armed = false;
    emit(outs, MA_LINK_OUT_OPEN_TRANSPORT);
    enter_phase(c, MA_LINK_PH_CONNECTING, now);
    /* After a drop the status stays HA_DOWN until the session is UP again: failed attempts do not
     * flip it back and forth. */
    if (!(c->status_set && c->status == MA_LINK_HA_DOWN)) {
        set_status(c, outs, MA_LINK_CONNECTING);
    }
}

/* ---- the active pipeline (CFG-03, D-15) ----------------------------------------------------- */

static void copy_field(char *dst, size_t cap, const char *src)
{
    size_t n = strlen(src);
    if (n >= cap) {
        n = cap - 1;
    }
    memcpy(dst, src, n);
    dst[n] = '\0';
}

/* Pick the pipeline the commands run in. The stored id wins when the list has it; otherwise the
 * preferred one is used and run commands omit the pipeline field. Returns false when the list
 * has nothing to resolve (no entries). */
static bool resolve_pipeline(ma_ha_link_core_t *c, const ma_ha_pipeline_list_t *l)
{
    const ma_ha_pipeline_t *pick = NULL;
    bool explicit_id = false;
    if (c->stored_pipeline[0] != '\0') {
        for (size_t i = 0; i < l->count; i++) {
            if (strcmp(l->pipelines[i].id, c->stored_pipeline) == 0) {
                pick = &l->pipelines[i];
                explicit_id = true;
                break;
            }
        }
    }
    if (pick == NULL && l->preferred[0] != '\0') {
        for (size_t i = 0; i < l->count; i++) {
            if (strcmp(l->pipelines[i].id, l->preferred) == 0) {
                pick = &l->pipelines[i];
                break;
            }
        }
    }
    if (pick == NULL && l->count > 0) {
        pick = &l->pipelines[0];
    }
    if (pick == NULL) {
        return false;
    }
    c->pipeline[0] = '\0';
    if (explicit_id) {
        copy_field(c->pipeline, sizeof(c->pipeline), pick->id);
    }
    copy_field(c->engine, sizeof(c->engine), pick->conversation_engine);
    copy_field(c->language, sizeof(c->language), pick->conversation_language);
    return true;
}

/* ---- messages -------------------------------------------------------------------------- */

static void send_auth(ma_ha_link_core_t *c, ma_ha_link_outs_t *outs, uint32_t now)
{
    (void)c;
    (void)now;
    ma_ha_link_out_t *o = emit(outs, MA_LINK_OUT_SEND_TEXT);
    o->send_kind = MA_LINK_SEND_AUTH;
}

static void request_pipeline_list(ma_ha_link_core_t *c, ma_ha_link_outs_t *outs, uint32_t now)
{
    uint32_t id = 0;
    if (pending_add(c, MA_LINK_CMD_PIPELINE_LIST, &id) == NULL) {
        drop(c, outs, now);
        return;
    }
    ma_ha_link_out_t *o = emit(outs, MA_LINK_OUT_SEND_TEXT);
    o->send_kind = MA_LINK_SEND_PIPELINE_LIST;
    o->id = id;
}

/* Once UP: ask for the conversation agents (one request per link-up). No slot, no request. */
static void request_agent_list(ma_ha_link_core_t *c, ma_ha_link_outs_t *outs, uint32_t now)
{
    uint32_t id = 0;
    agents_forget(c);
    if (pending_add(c, MA_LINK_CMD_AGENT_LIST, &id) == NULL) {
        return;
    }
    c->agents_wait = true;
    c->agents_id = id;
    c->agents_sent_ms = now;
    ma_ha_link_out_t *o = emit(outs, MA_LINK_OUT_SEND_TEXT);
    o->send_kind = MA_LINK_SEND_AGENT_LIST;
    o->id = id;
}

static void deliver(ma_ha_link_core_t *c, ma_ha_link_outs_t *outs, const char *json, size_t len)
{
    ma_ha_link_out_t *o = emit(outs, MA_LINK_OUT_DELIVER);
    o->msg = &c->msg;
    o->json = json;
    o->len = len;
}

static void on_result(ma_ha_link_core_t *c, ma_ha_link_outs_t *outs, uint32_t now, const char *json,
                      size_t len)
{
    ma_ha_link_pending_t *p = pending_find(c, c->msg.id);
    if (p == NULL) {
        c->dropped++;
        return;
    }
    uint8_t kind = p->kind;
    if (kind == MA_LINK_CMD_PIPELINE_LIST) {
        p->used = false;
        if (c->phase != MA_LINK_PH_LIST) {
            return;
        }
        int rc = ma_ha_parse_pipeline_list(json, len, &c->list);
        if (rc != 0 || !resolve_pipeline(c, &c->list)) {
            drop(c, outs, now);
            return;
        }
        enter_phase(c, MA_LINK_PH_UP, now);
        c->up_since_ms = now;
        set_status(c, outs, MA_LINK_UP);
        request_agent_list(c, outs, now);   /* after UP: the agents never delay it */
        return;
    }
    if (kind == MA_LINK_CMD_AGENT_LIST) {
        p->used = false;
        if (c->phase != MA_LINK_PH_UP || !c->agents_wait) {
            return;
        }
        /* An error or a malformed answer leaves the cache empty; it is never a drop. */
        c->agents_ok = ma_ha_parse_agent_list(json, len, &c->agents) == 0;
        c->agents_wait = false;
        c->agents_id = 0;
        return;
    }
    /* A subscription stays until its run ends; a failed result means no events will follow. */
    if (!is_subscription(kind) || !c->msg.success) {
        p->used = false;
    }
    if (c->phase == MA_LINK_PH_UP) {
        deliver(c, outs, json, len);
    }
}

static void on_event(ma_ha_link_core_t *c, ma_ha_link_outs_t *outs, const char *json, size_t len)
{
    ma_ha_link_pending_t *p = pending_find(c, c->msg.id);
    if (p == NULL) {
        c->dropped++;
        return;
    }
    bool end = c->msg.event == MA_HA_EV_RUN_END;
    if (c->phase == MA_LINK_PH_UP) {
        deliver(c, outs, json, len);
    }
    if (end) {
        p->used = false;
    }
}

static void on_text(ma_ha_link_core_t *c, ma_ha_link_outs_t *outs, const ma_ha_link_in_t *in)
{
    if (c->phase == MA_LINK_PH_IDLE) {
        c->dropped++;   /* a late message of a session that is gone */
        return;
    }
    if (in->text == NULL || ma_ha_parse(in->text, in->len, &c->msg) != 0) {
        c->bad++;
        return;
    }
    switch (c->msg.kind) {
    case MA_HA_MSG_AUTH_REQUIRED:
        /* Every auth_required is answered, also one that arrives mid-session. */
        if (c->phase == MA_LINK_PH_CONNECTING || c->phase == MA_LINK_PH_AUTH ||
            c->phase == MA_LINK_PH_LIST) {
            pending_clear(c);
            enter_phase(c, MA_LINK_PH_AUTH, in->now_ms);
        }
        send_auth(c, outs, in->now_ms);
        break;
    case MA_HA_MSG_AUTH_OK:
        if (c->phase == MA_LINK_PH_AUTH) {
            enter_phase(c, MA_LINK_PH_LIST, in->now_ms);
            request_pipeline_list(c, outs, in->now_ms);
        }
        break;
    case MA_HA_MSG_AUTH_INVALID:
        /* Hold: no retry until the settings change (Research Pitfall 4). */
        session_end(c, outs);
        c->auth_hold = true;
        c->retry_armed = false;
        set_status(c, outs, MA_LINK_AUTH_FAILED);
        break;
    case MA_HA_MSG_RESULT:
        on_result(c, outs, in->now_ms, in->text, in->len);
        break;
    case MA_HA_MSG_EVENT:
        on_event(c, outs, in->text, in->len);
        break;
    case MA_HA_MSG_PONG:
    case MA_HA_MSG_UNKNOWN:
        break;
    }
}

/* ---- the step -------------------------------------------------------------------------- */

void ma_ha_link_core_init(ma_ha_link_core_t *c, uint32_t seed, uint32_t now_ms)
{
    if (c == NULL) {
        return;
    }
    memset(c, 0, sizeof(*c));
    c->phase = MA_LINK_PH_IDLE;
    c->next_id = 1;
    c->rng = seed != 0 ? seed : 0x9E3779B9u;
    c->phase_start_ms = now_ms;
}

void ma_ha_link_core_step(ma_ha_link_core_t *c, const ma_ha_link_in_t *in, ma_ha_link_outs_t *outs)
{
    if (outs == NULL) {
        return;
    }
    outs->n = 0;
    if (c == NULL || in == NULL) {
        return;
    }
    uint32_t now = in->now_ms;

    /* Connected long enough: the next drop starts the backoff over. */
    if (c->phase == MA_LINK_PH_UP && elapsed(now, c->up_since_ms) >= MA_LINK_STABLE_MS) {
        c->attempt = 0;
    }
    /* The agent list never came: give it up, keep the link. */
    if (c->agents_wait && elapsed(now, c->agents_sent_ms) >= MA_LINK_AGENT_LIST_MS) {
        agents_give_up(c);
    }
    /* A connect that never finishes is a drop (the glue cannot be trusted to always report). */
    if ((c->phase == MA_LINK_PH_CONNECTING || c->phase == MA_LINK_PH_AUTH ||
         c->phase == MA_LINK_PH_LIST) &&
        elapsed(now, c->phase_start_ms) >= MA_LINK_HANDSHAKE_MS) {
        drop(c, outs, now);
    }

    switch (in->kind) {
    case MA_LINK_IN_WIFI:
        if (in->flag != c->wifi_up) {
            c->wifi_up = in->flag;
            c->retry_armed = false;
            c->attempt = 0;
            if (!c->wifi_up) {
                session_end(c, outs);
            }
        }
        break;
    case MA_LINK_IN_CONFIGURED: {
        c->configured = in->flag;
        c->stored_pipeline[0] = '\0';
        if (in->text != NULL && strlen(in->text) < sizeof(c->stored_pipeline)) {
            copy_field(c->stored_pipeline, sizeof(c->stored_pipeline), in->text);
        }
        /* New settings: a rejected token gets a new chance, the session restarts, attempt 0. */
        c->auth_hold = false;
        c->retry_armed = false;
        c->attempt = 0;
        if (c->phase == MA_LINK_PH_UP) {
            set_status(c, outs, MA_LINK_HA_DOWN);
        }
        session_end(c, outs);
        break;
    }
    case MA_LINK_IN_TRANSPORT_OPEN:
        if (c->phase == MA_LINK_PH_CONNECTING) {
            enter_phase(c, MA_LINK_PH_AUTH, now);
        }
        break;
    case MA_LINK_IN_TRANSPORT_CLOSED:
        drop(c, outs, now);   /* ignored when there is no session */
        break;
    case MA_LINK_IN_TEXT:
        on_text(c, outs, in);
        break;
    case MA_LINK_IN_TICK:
        break;
    case MA_LINK_IN_PAUSE:
        c->paused = true;
        if (c->phase != MA_LINK_PH_IDLE) {
            session_end(c, outs);
            set_status(c, outs, MA_LINK_HA_DOWN);
        }
        c->retry_armed = false;
        break;
    case MA_LINK_IN_RESUME:
        if (c->paused) {
            c->paused = false;
            c->attempt = 0;
            c->retry_armed = false;
        }
        break;
    }
    settle(c, outs, now);
}

/* ---- consumer commands ----------------------------------------------------------------- */

uint32_t ma_ha_link_core_cmd_begin(ma_ha_link_core_t *c, ma_ha_link_cmd_t kind, uint32_t sub_id)
{
    if (c == NULL || c->phase != MA_LINK_PH_UP || kind == MA_LINK_CMD_PIPELINE_LIST ||
        kind == MA_LINK_CMD_AGENT_LIST) {
        return 0;
    }
    if (kind == MA_LINK_CMD_UNSUBSCRIBE) {
        ma_ha_link_pending_t *sub = pending_find(c, sub_id);
        if (sub != NULL) {
            sub->used = false;   /* late events of it are dropped and counted */
        }
    }
    uint32_t id = 0;
    if (pending_add(c, kind, &id) == NULL) {
        return 0;
    }
    return id;
}

void ma_ha_link_core_cmd_abort(ma_ha_link_core_t *c, uint32_t id)
{
    ma_ha_link_pending_t *p = c != NULL ? pending_find(c, id) : NULL;
    if (p != NULL) {
        p->used = false;
    }
}

int ma_ha_link_core_build(const ma_ha_link_core_t *c, ma_ha_link_cmd_t kind, uint32_t id,
                          const char *text, uint32_t arg, char *out, size_t cap)
{
    if (c == NULL || out == NULL) {
        return -1;
    }
    const char *pipe = c->pipeline[0] != '\0' ? c->pipeline : NULL;
    switch (kind) {
    case MA_LINK_CMD_RUN_STT:
        return ma_ha_build_run_stt(out, cap, id, pipe, MA_LINK_RUN_SAMPLE_RATE, MA_LINK_RUN_TIMEOUT_S);
    case MA_LINK_CMD_CONVERSATION:
        /* D-18: the built-in intent engine, whatever engine the pipeline uses. */
        return ma_ha_build_conversation(out, cap, id, text, c->language, MA_HA_BUILTIN_AGENT, NULL);
    case MA_LINK_CMD_CONVERSATION_TO:
        return -1;   /* needs an agent id: ma_ha_link_core_build_conversation_to */
    case MA_LINK_CMD_RUN_TTS:
        return ma_ha_build_run_tts(out, cap, id, pipe, text, MA_LINK_RUN_TIMEOUT_S);
    case MA_LINK_CMD_UNSUBSCRIBE:
        return ma_ha_build_unsubscribe(out, cap, id, arg);
    case MA_LINK_CMD_PIPELINE_LIST:
        return ma_ha_build_pipeline_list(out, cap, id);
    case MA_LINK_CMD_AGENT_LIST:
        return ma_ha_build_agent_list(out, cap, id, c->language);
    }
    return -1;
}

int ma_ha_link_core_build_conversation_to(const ma_ha_link_core_t *c, uint32_t id, const char *text,
                                          const char *agent_id, const char *conversation_id_or_null,
                                          char *out, size_t cap)
{
    if (c == NULL || out == NULL || agent_id == NULL || agent_id[0] == '\0') {
        return -1;
    }
    return ma_ha_build_conversation(out, cap, id, text, c->language, agent_id, conversation_id_or_null);
}

const char *ma_ha_link_core_auto_agent(const ma_ha_link_core_t *c)
{
    if (c == NULL) {
        return NULL;
    }
    if (c->engine[0] != '\0' && strcmp(c->engine, MA_HA_BUILTIN_AGENT) != 0) {
        return c->engine;
    }
    return ma_ha_link_core_first_agent(c);
}

const char *ma_ha_link_core_first_agent(const ma_ha_link_core_t *c)
{
    /* The cache never holds the built-in agent (ma_ha_parse_agent_list drops it). */
    if (c != NULL && c->agents.count > 0 && strcmp(c->agents.agents[0].id, MA_HA_BUILTIN_AGENT) != 0) {
        return c->agents.agents[0].id;
    }
    return NULL;
}
