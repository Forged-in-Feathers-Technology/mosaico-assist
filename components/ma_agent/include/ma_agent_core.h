/*
 * ma_agent_core: the pure half of the voice channel into the ESP-Claw root agent (RTR-03, RTR-06).
 * No ESP-IDF and no ESP-Claw header: the glue (ma_agent.c) backs ma_agent_ops_t with the real
 * claw_agent_mgr calls, the host test backs it with a script.
 *
 * One voice request is in flight at a time. Every request that ends without its answer being read
 * (cancel, the 16 s backstop, a worker restart) is cancelled in ESP-Claw and its id is kept on an
 * abandoned list that every step polls, so a late response is always freed and never sits in the
 * shared core queue (RESEARCH Pitfall 5).
 *
 * The core never logs and never keeps request or reply text. A reply handed out through
 * ma_agent_event_t stays valid until ma_agent_core_release (or the next step).
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define MA_AGENT_CHANNEL "voice"
#define MA_AGENT_BACKSTOP_MS 16000
#define MA_AGENT_ABANDONED_MAX 8
#define MA_AGENT_ID_BASE 0x7A000001u   /* request ids come from a high range and are never 0 */
#define MA_SCREEN_GROUP_ID "cap_screen"   /* the agent screen capability group (UI-04, D-11, D-12); the one literal */

typedef enum {
    MA_AGENT_OK = 0,
    MA_AGENT_ERR_NO_KEY,
    MA_AGENT_ERR_KEY_REJECTED,
    MA_AGENT_ERR_UNREACHABLE,
    MA_AGENT_ERR_TIMEOUT
} ma_agent_err_t;

typedef enum {
    MA_AGENT_READY = 0,
    MA_AGENT_NOT_READY_NO_KEY
} ma_agent_ready_t;

/* One response read from ESP-Claw. The ops contract: the core frees (free_resp) every response it
 * received before it calls receive again, so the glue may back this with one slot. */
typedef struct {
    bool ok;                   /* the core answered with status OK */
    const char *text;          /* final response text (may be NULL or empty) */
    const char *error_message; /* error text of a failed run (may be NULL) */
} ma_agent_resp_t;

typedef struct {
    /* Post the user text as request request_id; 0 on success. */
    int (*post)(void *ctx, const char *text, uint32_t request_id);
    /* Read the response of request_id, waiting up to wait_ms; 0 when one was read into out. */
    int (*receive)(void *ctx, uint32_t request_id, uint32_t wait_ms, ma_agent_resp_t *out);
    /* Cancel request_id in ESP-Claw (called once per abandoned request). */
    int (*cancel)(void *ctx, uint32_t request_id);
    /* Free a response read by receive. */
    void (*free_resp)(void *ctx, ma_agent_resp_t *r);
} ma_agent_ops_t;

typedef struct {
    uint32_t turn_id;
    bool reply;           /* true: text is the final reply; false: err says why there is none */
    const char *text;     /* valid until ma_agent_core_release or the next step */
    ma_agent_err_t err;
} ma_agent_event_t;

typedef struct {
    uint32_t posted, replied, errors, cancelled, drained, drain_lost;
} ma_agent_stats_t;

typedef struct {
    bool busy;
    uint32_t turn_id;
    uint32_t req_id;
    uint32_t start_ms;
    uint32_t next_id;
    uint32_t wait_ms;                       /* receive wait for the in-flight id */
    bool pending_free;                      /* a response handed out by step is not freed yet */
    ma_agent_resp_t held;
    uint32_t abandoned[MA_AGENT_ABANDONED_MAX];
    size_t n_abandoned;
    ma_agent_stats_t stats;
} ma_agent_core_t;

void ma_agent_core_init(ma_agent_core_t *core, uint32_t wait_ms);

/* Post one request. MA_AGENT_OK when it is in flight. A busy core, empty text or a failed post
 * gives MA_AGENT_ERR_UNREACHABLE and nothing is in flight for that turn. */
ma_agent_err_t ma_agent_core_submit(ma_agent_core_t *core, const ma_agent_ops_t *ops, void *ctx,
                                    uint32_t turn_id, const char *text, uint32_t now_ms);

/* The glue posted through a path that chose its own id (RESEARCH A13): follow that id. */
void ma_agent_core_adopt_id(ma_agent_core_t *core, uint32_t request_id);

/* Cancel turn_id when it is the one in flight (no reply or error follows); else nothing. */
void ma_agent_core_cancel(ma_agent_core_t *core, const ma_agent_ops_t *ops, void *ctx, uint32_t turn_id);

/* A restarted worker: whatever was in flight is cancelled and drained, no event follows. */
void ma_agent_core_restart(ma_agent_core_t *core, const ma_agent_ops_t *ops, void *ctx);

/* Poll the abandoned ids, then the in-flight id. True when *out holds an event. */
bool ma_agent_core_step(ma_agent_core_t *core, const ma_agent_ops_t *ops, void *ctx, uint32_t now_ms,
                        ma_agent_event_t *out);

/* Free the response behind the last event (idempotent). */
void ma_agent_core_release(ma_agent_core_t *core, const ma_agent_ops_t *ops, void *ctx);

void ma_agent_core_stats(const ma_agent_core_t *core, ma_agent_stats_t *out);

/* 0 when no request is in flight. */
uint32_t ma_agent_core_inflight_id(const ma_agent_core_t *core);

ma_agent_err_t ma_agent_map_error(const char *error_message);
ma_agent_ready_t ma_agent_readiness(const char *api_key, const char *provider);

/* The tool policy (D-14). A request is a voice request when is_voice_request is set or channel is
 * MA_AGENT_CHANNEL. group_id is the capability group of the tool. */
bool ma_agent_authorize(const char *channel, bool is_voice_request, const char *group_id);

const char *ma_agent_voice_prompt(void);

#ifdef __cplusplus
}
#endif
