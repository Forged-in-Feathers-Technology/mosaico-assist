/*
 * ma_ha_test_core: the Test-connection step machine, pure C (no IDF header, no logging).
 *
 * One Test connection (CFG-02, CFG-03) is: a REST pre-flight GET /api/ without redirects, then a
 * WebSocket session: auth_required, auth, auth_ok, auth/current_user (id 1),
 * assist_pipeline/pipeline/list (id 2) and then conversation/agent/list (id 3, D-11). The glue in ma_ha_link_test.c owns the sockets and feeds
 * what happened in as inputs; this core says what to do next. It never builds the auth message
 * (the glue does, so the token never enters this core's buffers) and holds no secret.
 *
 * Order, D-17 (Research Open Question 7): auth, auth_ok, auth/current_user, pipeline/list. An
 * admin token is a warning, never a refusal: ok stays true and the list is still returned.
 * The agent list is asked only after a pipeline list that parsed (a test that failed earlier never
 * sends it) and is a best effort: an error answer, silence for MA_HA_TEST_AGENTS_MS, the budget
 * running out or the connection dropping end the test with the cause the pipeline list gave,
 * agents empty and agents_ok false. It never changes cause or ok.
 * Host test: tools/ci/test_ma_ha_link_host.py.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "ma_ha_proto.h"

#ifdef __cplusplus
extern "C" {
#endif

/* The whole test ends within this many milliseconds, with cause timeout (D-13). */
#define MA_HA_TEST_BUDGET_MS    10000u
/* How long the agent-list step waits for its answer, inside the budget above (D-11). */
#define MA_HA_TEST_AGENTS_MS    3000u
/* Ids of the three requests the machine asks the glue to send. */
#define MA_HA_TEST_ID_USER      1u
#define MA_HA_TEST_ID_LIST      2u
#define MA_HA_TEST_ID_AGENTS    3u

typedef enum {
    MA_HA_TEST_IDLE = 0,
    MA_HA_TEST_RUNNING,
    MA_HA_TEST_DONE,
} ma_ha_test_state_t;

/* What GET /api/ha/test reports. ok is true for cause ok and for cause no_pipeline. */
typedef struct {
    ma_ha_test_state_t state;
    ma_ha_cause_t cause;
    bool ok;
    bool admin;
    int32_t http_status;                 /* pre-flight or handshake status; 0 when none */
    char ha_version[MA_HA_VERSION_MAX];
    ma_ha_pipeline_list_t list;          /* about 4.6 KB; preferred is list.preferred */
    ma_ha_agent_list_t agents;           /* about 1 KB; up to 8, built-in left out (D-11) */
    bool agents_ok;                      /* the agent list answered and parsed; false = agents empty */
} ma_ha_test_result_t;

typedef enum {
    MA_HA_TEST_IN_PREFLIGHT,     /* the REST pre-flight answered: status, api_root */
    MA_HA_TEST_IN_TRANSPORT,     /* the connection failed: transport */
    MA_HA_TEST_IN_WS_TEXT,       /* one complete WebSocket text message */
    MA_HA_TEST_IN_TICK,          /* time passed */
} ma_ha_test_in_kind_t;

typedef struct {
    ma_ha_test_in_kind_t kind;
    uint32_t now_ms;                       /* every kind: monotonic milliseconds */
    int32_t status;                        /* PREFLIGHT: HTTP status */
    bool api_root;                         /* PREFLIGHT: a 2xx body was the HA API root */
    const ma_ha_cause_in_t *transport;     /* TRANSPORT: error codes; stage is set by the core */
    const char *text;                      /* WS_TEXT */
    size_t len;                            /* WS_TEXT */
} ma_ha_test_input_t;

typedef enum {
    MA_HA_TEST_ACT_NONE,         /* nothing to do */
    MA_HA_TEST_ACT_OPEN_WS,      /* pre-flight passed: open the WebSocket */
    MA_HA_TEST_ACT_SEND,         /* send one text message of kind send_kind with id send_id */
    MA_HA_TEST_ACT_DONE,         /* finished: result is valid, close everything */
} ma_ha_test_act_t;

typedef enum {
    MA_HA_TEST_SEND_AUTH,
    MA_HA_TEST_SEND_CURRENT_USER,
    MA_HA_TEST_SEND_PIPELINE_LIST,
    MA_HA_TEST_SEND_AGENT_LIST,
} ma_ha_test_send_t;

typedef struct {
    ma_ha_test_act_t act;
    ma_ha_test_send_t send_kind;
    uint32_t send_id;                      /* 0 for AUTH */
    const ma_ha_test_result_t *result;     /* ACT_DONE: points into the machine */
} ma_ha_test_output_t;

typedef enum {
    MA_HA_TEST_PH_PREFLIGHT,
    MA_HA_TEST_PH_WAIT_AUTH_REQUIRED,
    MA_HA_TEST_PH_WAIT_AUTH_OK,
    MA_HA_TEST_PH_WAIT_USER,
    MA_HA_TEST_PH_WAIT_LIST,
    MA_HA_TEST_PH_WAIT_AGENTS,
    MA_HA_TEST_PH_DONE,
} ma_ha_test_phase_t;

typedef struct {
    ma_ha_test_phase_t phase;
    uint32_t start_ms;
    uint32_t agents_ms;       /* when the agent list was asked */
    ma_ha_cause_in_t list_ci; /* what the pipeline list concluded; the agent step ends with it */
    ma_ha_test_result_t result;
    ma_ha_msg_t msg;          /* parse scratch, about 3.2 KB */
} ma_ha_test_t;               /* about 9 KB: heap, never a task stack */

/* Cheap checks done before a test starts. Returns MA_HA_CAUSE_OK, MA_HA_CAUSE_URL_INVALID (url
 * fails ma_ha_url_validate or is empty) or MA_HA_CAUSE_NO_TOKEN (no token given and none stored). */
ma_ha_cause_t ma_ha_test_precheck(const char *url, bool token_given, bool token_stored);

/* "http(s)://host[:port]/api/" built from a validated base (the REST pre-flight target).
 * Returns the length, or -1 when it does not fit in cap. */
int ma_ha_test_api_url(const ma_ha_url_t *base, char *out, size_t cap);

/* The pre-flight body check: does it look like the Home Assistant API root
 * ({"message":"API running."})? Looks at the first len bytes only. */
bool ma_ha_test_body_is_api_root(const char *body, size_t len);

void ma_ha_test_init(ma_ha_test_t *t, uint32_t now_ms);

/* The language the agent list is asked in (D-11): the preferred pipeline's language, else the first
 * pipeline's, else NULL (Home Assistant then uses its own). Valid while the machine lives. */
const char *ma_ha_test_agent_language(const ma_ha_test_t *t);

/* Feed one input; fills *out. After ACT_DONE every further input gives ACT_NONE. */
void ma_ha_test_step(ma_ha_test_t *t, const ma_ha_test_input_t *in, ma_ha_test_output_t *out);

#ifdef __cplusplus
}
#endif
