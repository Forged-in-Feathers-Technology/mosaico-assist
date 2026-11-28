/*
 * ma_router: the seam between "HA answered" and "hand the transcript to the on-device agent".
 *
 * Phase 2: ma_router_route always returns MA_ROUTE_SPEAK_HA, so Home Assistant's text is spoken on
 * every outcome, including its own apology on a miss. Phase 3 changes the body of the function,
 * nothing else: the turn core already passes every conversation result through it before it asks
 * HA to speak. Pure C, no IDF header.
 */
#pragma once

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    const char *speech;         /* HA's response text, may be NULL or empty */
    const char *response_type;  /* "action_done", "query_answer", "error", ..., may be NULL */
    const char *code;           /* "no_intent_match", "no_valid_targets", "failed_to_handle", ... or NULL */
} ma_router_input_t;

typedef enum {
    MA_ROUTE_SPEAK_HA = 0,  /* speak HA's text through the TTS run */
    MA_ROUTE_HANDOFF = 1,   /* Phase 3: hand the transcript to the agent (unused in Phase 2) */
} ma_route_t;

/** Decide who answers. `in` may be NULL. Phase 2: always MA_ROUTE_SPEAK_HA. */
ma_route_t ma_router_route(const ma_router_input_t *in);

#ifdef __cplusplus
}
#endif
