/*
 * ma_ha_link_core: the persistent Home Assistant session as a pure state machine (HA-01), no IDF
 * header, no logging, no clock of its own, no secret.
 *
 * The glue (ma_ha_link.c) owns the sockets and the task and feeds in what happened (Wi-Fi up or
 * down, settings present, transport open or closed, one complete text message, time passing,
 * pause and resume); this core says what to do: open or release the transport, send a text of a
 * given kind, report a status, deliver a parsed message to the consumer. It never builds the auth
 * text (the glue does, so the token never enters the core). Every input carries a monotonic
 * now_ms; differences are wrap-safe.
 *
 * One session lives from OPEN_TRANSPORT to CLOSE_TRANSPORT. CLOSE_TRANSPORT means "release the
 * transport, closing it if it is still open"; after it the core takes no input of that session
 * (a TRANSPORT_CLOSED that arrives with no session is ignored, so a drop is reported once).
 * Command ids start at 1 and are never reused for the life of the core, not only of a session:
 * a late answer of a closed session cannot match a pending entry of the next one.
 *
 * Host test: tools/ci/test_ma_ha_link_core_host.py.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "ma_ha_proto.h"

#ifdef __cplusplus
extern "C" {
#endif

#define MA_LINK_PENDING_MAX    16        /* commands and subscriptions in flight */
#define MA_LINK_HANDSHAKE_MS   20000u    /* connect, auth and pipeline resolve must end within this */
#define MA_LINK_STABLE_MS      60000u    /* connected this long resets the backoff attempt counter */
#define MA_LINK_RUN_TIMEOUT_S  20u       /* every assist_pipeline/run carries "timeout":20 (PR-01) */
#define MA_LINK_RUN_SAMPLE_RATE 16000u
#define MA_LINK_OUT_MAX        8
#define MA_LINK_PIPELINE_CAP   64        /* pipeline id with its NUL (same as ma_ha_cfg) */
#define MA_LINK_AGENT_LIST_MS  20000u    /* an agent list left unanswered this long is given up on */
#define MA_LINK_SAT_RETRY_MS   60000u    /* satellite template re-sent this long after a render found nothing */
#define MA_LINK_ENT_OUT_MAX    3         /* entity outputs one incoming event can produce */

typedef enum {
    MA_LINK_UNCONFIGURED,   /* no URL or no token */
    MA_LINK_WIFI_DOWN,      /* Wi-Fi is not connected: no attempt is made */
    MA_LINK_CONNECTING,     /* a session is being opened for the first time (or after Wi-Fi/settings) */
    MA_LINK_UP,             /* authenticated and the active pipeline is resolved */
    MA_LINK_HA_DOWN,        /* the session dropped or cannot be opened; reconnecting with backoff */
    MA_LINK_AUTH_FAILED,    /* Home Assistant rejected the token: held until the settings change */
} ma_ha_link_status_t;

/* Commands the consumer sends; also the kind recorded for each pending id. */
typedef enum {
    MA_LINK_CMD_RUN_STT = 0,
    MA_LINK_CMD_CONVERSATION,
    MA_LINK_CMD_RUN_TTS,
    MA_LINK_CMD_UNSUBSCRIBE,
    MA_LINK_CMD_PIPELINE_LIST,   /* the core's own request after auth_ok */
    MA_LINK_CMD_CONVERSATION_TO, /* a conversation to a chosen agent (D-02); the result is delivered
                                    like MA_LINK_CMD_CONVERSATION's */
    MA_LINK_CMD_AGENT_LIST,      /* the core's own request once UP; its answer is consumed by the core */
    MA_LINK_CMD_SUBSCRIBE_ENTITIES, /* the core's own: the question helper and the camera switch (D-21, D-20) */
    MA_LINK_CMD_RENDER_TEMPLATE,    /* the core's own: satellite discovery (D-22) */
    MA_LINK_CMD_CALL_SERVICE,       /* the core's own: the occupancy helper (PRES-02); built by set_occupancy */
    MA_LINK_CMD_ANSWER,             /* a consumer command: write the answer helper (D-21); text is the answer */
} ma_ha_link_cmd_t;

typedef enum {
    MA_LINK_IN_WIFI,             /* flag: Wi-Fi connected */
    MA_LINK_IN_CONFIGURED,       /* flag: URL and token present; text: stored pipeline id; every
                                    call means the settings (may have) changed */
    MA_LINK_IN_TRANSPORT_OPEN,   /* the WebSocket connected */
    MA_LINK_IN_TRANSPORT_CLOSED, /* the WebSocket closed, failed or timed out */
    MA_LINK_IN_TEXT,             /* text, len: one complete message */
    MA_LINK_IN_TICK,             /* time passed */
    MA_LINK_IN_PAUSE,
    MA_LINK_IN_RESUME,
} ma_ha_link_in_kind_t;

typedef struct {
    ma_ha_link_in_kind_t kind;
    uint32_t now_ms;
    bool flag;
    const char *text;
    size_t len;
} ma_ha_link_in_t;

typedef enum {
    MA_LINK_OUT_OPEN_TRANSPORT,
    MA_LINK_OUT_CLOSE_TRANSPORT,
    MA_LINK_OUT_SEND_TEXT,       /* the core's own sends: auth, the pipeline list, the agent list */
    MA_LINK_OUT_STATUS,
    MA_LINK_OUT_DELIVER,         /* msg, json, len are valid only until the next call */
    MA_LINK_OUT_ENTITY,          /* entity_kind, json = the state text, len; valid until the next call */
    MA_LINK_OUT_SATELLITE,       /* json = the discovered satellite id, "" when none; valid until the next call */
} ma_ha_link_act_t;

typedef enum {
    MA_LINK_ENTITY_QUESTION,     /* a new non-empty text in the question helper (one per change) */
    MA_LINK_ENTITY_CONTROL,      /* the camera switch state: on, off, unavailable, unknown (D-20) */
} ma_ha_link_entity_t;

typedef enum {
    MA_LINK_SEND_AUTH,
    MA_LINK_SEND_PIPELINE_LIST,
    MA_LINK_SEND_AGENT_LIST,     /* after UP: build with ma_ha_link_core_build(MA_LINK_CMD_AGENT_LIST) */
    MA_LINK_SEND_SUBSCRIBE_ENTITIES,   /* build with MA_LINK_CMD_SUBSCRIBE_ENTITIES */
    MA_LINK_SEND_RENDER_TEMPLATE,      /* build with MA_LINK_CMD_RENDER_TEMPLATE */
    MA_LINK_SEND_OCCUPANCY,            /* build with MA_LINK_CMD_CALL_SERVICE */
    MA_LINK_SEND_UNSUBSCRIBE_ENTITIES, /* build with MA_LINK_CMD_UNSUBSCRIBE, arg = out.arg */
} ma_ha_link_send_t;

typedef struct {
    ma_ha_link_act_t act;
    ma_ha_link_send_t send_kind;
    uint32_t id;                 /* SEND_TEXT: the command id (0 for auth) */
    uint32_t arg;                /* SEND_UNSUBSCRIBE_ENTITIES: the subscription to end */
    ma_ha_link_entity_t entity_kind;   /* OUT_ENTITY */
    ma_ha_link_status_t status;
    const ma_ha_msg_t *msg;
    const char *json;
    size_t len;
} ma_ha_link_out_t;

typedef struct {
    size_t n;
    ma_ha_link_out_t o[MA_LINK_OUT_MAX];
} ma_ha_link_outs_t;

typedef enum {
    MA_LINK_PH_IDLE,             /* no session */
    MA_LINK_PH_CONNECTING,       /* OPEN_TRANSPORT issued, transport not open yet */
    MA_LINK_PH_AUTH,             /* open, waiting for auth_required / auth_ok */
    MA_LINK_PH_LIST,             /* authenticated, pipeline/list requested */
    MA_LINK_PH_UP,
} ma_ha_link_phase_t;

typedef struct {
    uint32_t id;
    uint8_t kind;                /* ma_ha_link_cmd_t */
    bool used;
} ma_ha_link_pending_t;

typedef struct {
    /* inputs seen */
    bool wifi_up;
    bool configured;
    bool paused;
    bool auth_hold;
    char stored_pipeline[MA_LINK_PIPELINE_CAP];
    /* session */
    ma_ha_link_phase_t phase;
    uint32_t phase_start_ms;
    uint32_t up_since_ms;
    uint32_t next_id;
    ma_ha_link_pending_t pending[MA_LINK_PENDING_MAX];
    /* what is reported */
    ma_ha_link_status_t status;
    bool status_set;
    /* resolved active pipeline */
    char pipeline[MA_LINK_PIPELINE_CAP];   /* "" when the preferred pipeline is used */
    char engine[64];
    char language[16];
    /* conversation agents (D-09): asked once per link-up, never worth a drop */
    ma_ha_agent_list_t agents;   /* RAM bound: MA_HA_AGENTS_MAX x 128 bytes = 1 KB (RESEARCH Pitfall 14) */
    bool agents_ok;              /* a good answer was cached (it may list no agent) */
    bool agents_wait;            /* the request is out and unanswered */
    uint32_t agents_id;          /* its command id while agents_wait */
    uint32_t agents_sent_ms;
    /* reconnect */
    uint32_t attempt;
    uint32_t retry_at_ms;
    bool retry_armed;
    uint32_t rng;
    /* entities: the question helper, the camera switch and the occupancy helper (D-20, D-21, PRES-02).
     * Nothing is subscribed or sent until ma_ha_link_core_set_entities is called once. */
    bool ent_enabled;
    bool ent_dirty;              /* (re)subscribe at the next step while UP */
    char control[MA_HA_ENTITY_ID_CAP];     /* camera switch entity, "" when none */
    char occ_entity[MA_HA_ENTITY_ID_CAP];  /* occupancy helper, "" when none */
    uint32_t ent_sub_id;         /* the live entity subscription, 0 when none */
    char question_seen[MA_HA_STATE_MAX];   /* last state of the question helper (snapshot or change) */
    char ent_text[MA_LINK_ENT_OUT_MAX][MA_HA_STATE_MAX];   /* what OUT_ENTITY points at */
    size_t ent_text_n;
    bool occ_set;                /* a desired occupancy exists */
    bool occ_desired;
    bool occ_sent_valid;         /* occ_sent was sent in this session */
    bool occ_sent;
    /* satellite id (D-22) */
    char device_name[MA_HA_SAT_NAME_MAX + 1];   /* "" when the name is unusable: no template is sent */
    char sat_manual[MA_HA_ENTITY_ID_CAP];
    char sat_found[MA_HA_ENTITY_ID_CAP];        /* discovered by the template, "" when not exactly one */
    bool tmpl_dirty;
    uint32_t tmpl_sub_id;
    bool tmpl_sent;              /* a template went out in this session, at tmpl_sent_ms */
    uint32_t tmpl_sent_ms;
    /* counters */
    unsigned dropped;            /* messages with an unknown id */
    unsigned bad;                /* messages that did not parse */
    unsigned helper_errors;      /* an answer or occupancy call, or the entity subscription, failed */
    unsigned questions;          /* OUT_ENTITY(QUESTION) produced */
    unsigned template_errors;    /* the satellite template failed or returned something unusable */
    /* scratch (heap, never a task stack) */
    ma_ha_msg_t msg;             /* about 3.2 KB */
    ma_ha_pipeline_list_t list;  /* about 4.6 KB */
} ma_ha_link_core_t;             /* about 9 KB */

void ma_ha_link_core_init(ma_ha_link_core_t *c, uint32_t seed, uint32_t now_ms);

/* Feed one input; fills *outs (cleared first). */
void ma_ha_link_core_step(ma_ha_link_core_t *c, const ma_ha_link_in_t *in, ma_ha_link_outs_t *outs);

/* A consumer command: reserves a fresh id and a pending slot. Returns the id, or 0 when the
 * link is not UP, the table is full or the kind is one of the core's own requests. UNSUBSCRIBE: sub_id is the subscription to end; its
 * pending entry is dropped at once so late events for it are dropped and counted. */
uint32_t ma_ha_link_core_cmd_begin(ma_ha_link_core_t *c, ma_ha_link_cmd_t kind, uint32_t sub_id);
/* The send of a begun command failed: forget it. */
void ma_ha_link_core_cmd_abort(ma_ha_link_core_t *c, uint32_t id);
/* Build the text of a begun command with the resolved pipeline (run commands omit the pipeline
 * field when the preferred pipeline is used). MA_LINK_CMD_CONVERSATION is step 1: it always
 * addresses the built-in agent (D-18), never the pipeline's engine, with the pipeline's language.
 * MA_LINK_CMD_CONVERSATION_TO has its own builder below (it needs an agent id): here it gives -1.
 * MA_LINK_CMD_AGENT_LIST builds the agent list request with the pipeline's language.
 * text: the conversation or speech text. arg: UNSUBSCRIBE's subscription id.
 * Returns the length or -1. */
int ma_ha_link_core_build(const ma_ha_link_core_t *c, ma_ha_link_cmd_t kind, uint32_t id,
                          const char *text, uint32_t arg, char *out, size_t cap);

/* The agent "Automatic" means (D-09), or NULL when there is none: the pipeline's engine when it is
 * not empty and not MA_HA_BUILTIN_AGENT, else the first agent Home Assistant listed (the cache holds
 * none of the built-in agent), else NULL. Never MA_HA_BUILTIN_AGENT and never an id Home Assistant
 * did not report. The pointer stays valid until the next ma_ha_link_core_step. */
const char *ma_ha_link_core_auto_agent(const ma_ha_link_core_t *c);

/* The first agent Home Assistant listed (the cache holds none of the built-in agent), or NULL when
 * the cache is empty: what a Home Assistant brain with no agent chosen uses (review WR-03). Unlike
 * the Automatic agent it ignores the pipeline's engine. Valid until the next ma_ha_link_core_step. */
const char *ma_ha_link_core_first_agent(const ma_ha_link_core_t *c);

/* Build the text of a begun MA_LINK_CMD_CONVERSATION_TO: conversation/process to agent_id with the
 * pipeline's language, and conversation_id only when it is not NULL or empty (D-02, D-07).
 * Returns the length, or -1 for an empty agent id, a NULL text or a buffer that is too small. */
int ma_ha_link_core_build_conversation_to(const ma_ha_link_core_t *c, uint32_t id, const char *text,
                                          const char *agent_id, const char *conversation_id_or_null,
                                          char *out, size_t cap);

/*
 * Entities (D-20, D-21, PRES-02, D-22). These record what the device wants; the matching sends and
 * outputs come out of the NEXT ma_ha_link_core_step (the glue feeds a tick right after the call), so
 * a call made while the link is down costs nothing and is applied at the next UP.
 *
 * set_entities: control (the camera switch) and occupancy (an input_boolean) are entity ids or ""
 *   for none; a value that is not a valid entity id counts as "". The first call turns the entity
 *   subscription on (question helper, plus control when set). A changed control while UP
 *   unsubscribes the old subscription and subscribes the new list without a reconnect.
 * set_satellite: device_name feeds the discovery template (outside ^[A-Za-z0-9 _-]{1,32}$ it is
 *   ignored: no template); manual_id is the fallback assist_satellite id ("" none).
 * set_occupancy: the desired state, sent as turn_on/turn_off while UP when it differs from what was
 *   sent in this session, and again after every (re)connect; the latest state wins.
 * satellite_id: the effective id: the discovered one when the template found exactly one, else the
 *   manual one, else NULL.
 */
void ma_ha_link_core_set_entities(ma_ha_link_core_t *c, const char *control_or_empty,
                                  const char *occupancy_or_empty, uint32_t now_ms);
void ma_ha_link_core_set_satellite(ma_ha_link_core_t *c, const char *device_name,
                                   const char *manual_id_or_empty, uint32_t now_ms);
void ma_ha_link_core_set_occupancy(ma_ha_link_core_t *c, bool occupied, uint32_t now_ms);
const char *ma_ha_link_core_satellite_id(const ma_ha_link_core_t *c);

static inline bool ma_ha_link_core_ready(const ma_ha_link_core_t *c)
{
    return c->phase == MA_LINK_PH_UP;
}

#ifdef __cplusplus
}
#endif
