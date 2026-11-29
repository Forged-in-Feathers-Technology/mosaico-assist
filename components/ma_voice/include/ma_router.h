/*
 * ma_router: who answers a conversation result. Pure C, no IDF header.
 *
 * D-01 (amended 2026-11-29 after the 03-13 bench): Home Assistant answers everything it understood and
 * everything it refused on purpose. A structured miss, response_type exactly "error" with code exactly
 * "no_intent_match" or "no_valid_targets" (case-sensitive byte compare), hands the turn to a fallback
 * brain. no_valid_targets is HA's sentence patterns reading a general question as a device query; when
 * no brain can take it, HA's own sentence is spoken (a no_intent_match with no brain is FAIL).
 * failed_to_handle and every other code are spoken as HA wrote them. The decision NEVER reads the
 * speech text: HA's apology wording is data, not a signal.
 *
 * D-09: which brain takes a miss is configuration. Off and an unconfigured Home Assistant brain end
 * the turn (FAIL, nothing is spoken); ESP-Claw that is not ready ends it as "no key". A Home
 * Assistant brain with no agent chosen (an empty id) uses the first agent HA lists (review WR-03);
 * it is unconfigured only when HA lists none.
 * The built-in agent conversation.home_assistant is never a fallback brain (it is the one that
 * just missed).
 */
#pragma once

#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

/** The built-in intent engine; step 1 of every turn addresses it, and it is never a fallback brain. */
#define MA_ROUTER_BUILTIN_AGENT "conversation.home_assistant"

typedef struct {
    const char *speech;         /* HA's response text, may be NULL or empty; the decision never reads it */
    const char *response_type;  /* "action_done", "query_answer", "error", ..., may be NULL */
    const char *code;           /* "no_intent_match", "no_valid_targets", "failed_to_handle", ... or NULL */
} ma_router_input_t;

typedef enum {
    MA_BRAIN_AUTO = 0,  /* a Home Assistant AI agent when one is available, else no brain */
    MA_BRAIN_CLAW = 1,  /* the on-device ESP-Claw agent */
    MA_BRAIN_HA = 2,    /* the chosen Home Assistant AI agent */
    MA_BRAIN_OFF = 3,   /* no fallback brain */
} ma_brain_t;

typedef struct {
    ma_brain_t brain;
    const char *ha_agent_id;    /* the chosen agent for MA_BRAIN_HA; NULL or "" when none */
    const char *auto_agent_id;  /* the agent Automatic would use; NULL or "" when there is none */
    const char *first_agent_id; /* MA_BRAIN_HA with no chosen agent: the first agent HA lists; NULL or "" when none */
    bool claw_ready;            /* the ESP-Claw agent has what it needs (a key) */
} ma_router_cfg_t;

typedef enum {
    MA_ROUTE_SPEAK_HA = 0,        /* speak HA's text through the TTS run */
    MA_ROUTE_HANDOFF_CLAW = 1,    /* the on-device agent answers */
    MA_ROUTE_HANDOFF_HA_AI = 2,   /* a second conversation/process to a Home Assistant AI agent */
    MA_ROUTE_FAIL = 3,            /* a miss and no brain can answer: error, nothing is spoken */
} ma_route_t;

typedef enum {
    MA_ROUTE_FAIL_NONE = 0,
    MA_ROUTE_FAIL_NO_BRAIN,
    MA_ROUTE_FAIL_NO_KEY,
} ma_route_fail_t;

typedef struct {
    ma_route_t route;
    const char *agent_id;  /* MA_ROUTE_HANDOFF_HA_AI: the agent to address (points into the cfg) */
    ma_route_fail_t fail;  /* MA_ROUTE_FAIL: why */
} ma_route_decision_t;

/** Decide who answers. `in` may be NULL (speak HA). `cfg` NULL means brain Off. */
ma_route_decision_t ma_router_route(const ma_router_input_t *in, const ma_router_cfg_t *cfg);

#ifdef __cplusplus
}
#endif
