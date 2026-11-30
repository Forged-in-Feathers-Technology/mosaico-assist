/* ma_agent: IDF glue for the voice channel into the ESP-Claw root agent. See ma_agent.h. The policy
 * and bookkeeping live in ma_agent_core.c (host tested); this file only backs them with the real
 * claw_agent_mgr calls, one worker task and the three hooks (authorizer, context, tool observer).
 * The hooks are installed by ma_agent_install_policy, from the cap_ha_tools registration inside
 * app_claw_start (review WR-02), not by the worker start.
 *
 * Logs carry request ids, turn ids, codes, durations and counters only: never request text, reply
 * text or entity text. */
#include "ma_agent.h"

#include <inttypes.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

#include "app_config.h"
#include "claw_agent_mgr.h"
#include "claw_cap.h"
#include "claw_core.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "ma_ha_tools.h"

static const char *TAG = "ma_agent";

#define WORKER_STACK 6144
#define WORKER_PRIO 5
#define QUEUE_LEN 8
#define RECEIVE_WAIT_MS 200
#define IDLE_WAIT_MS 200
#define POST_TIMEOUT_MS 1000
#define SNAPSHOT_MAX 3072
#define VOICE_ID_RING 16

/* The context hook of the app_claw fork (components/app_claw/app_claw.c, plan 03-07). */
esp_err_t app_claw_set_voice_context_hook(claw_core_context_provider_collect_fn collect, void *user_ctx);

typedef enum { Q_SUBMIT = 0, Q_CANCEL } q_kind_t;

typedef struct {
    uint8_t kind;
    uint32_t turn;
    char *text;   /* heap copy owned by the worker once queued (Q_SUBMIT only) */
} q_item_t;

/* The ESP-Claw side of the core's ops: one response slot (the core frees before it receives again). */
typedef struct {
    claw_core_response_t resp;
    uint32_t adopted;   /* the id of a fallback post (RESEARCH A13), 0 otherwise */
} glue_t;

static QueueHandle_t s_q;
static bool s_started;
static bool s_policy;            /* ma_agent_install_policy succeeded (main task only) */
static ma_agent_cbs_t s_cbs;
static ma_agent_core_t s_core;   /* the worker task only */
static glue_t s_glue;            /* the worker task only */

/* Read by the claw core task (authorizer, context hook, observer), written by the worker. */
static volatile uint32_t s_cur_req;
static volatile uint32_t s_cur_turn;
static volatile uint32_t s_voice_ids[VOICE_ID_RING];
static volatile uint32_t s_voice_next;
static volatile bool s_posting;   /* a fallback post is under way: its id is not known yet */

static uint32_t now_ms(void)
{
    return (uint32_t)(esp_timer_get_time() / 1000);
}

static void note_voice_id(uint32_t id)
{
    if (id != 0) {
        s_voice_ids[s_voice_next % VOICE_ID_RING] = id;
        s_voice_next = s_voice_next + 1;
    }
}

/* A request is a voice request by its channel, by an id the worker posted (the fallback post has no
 * channel, RESEARCH A13), or, while a fallback post is under way, by having no channel at all
 * (a safe over-approximation for those few milliseconds). */
static bool is_voice_request(const char *channel, uint32_t request_id)
{
    if (channel != NULL && strcmp(channel, MA_AGENT_CHANNEL) == 0) {
        return true;
    }
    if (request_id != 0) {
        for (size_t i = 0; i < VOICE_ID_RING; i++) {
            if (s_voice_ids[i] == request_id) {
                return true;
            }
        }
    }
    return s_posting && (channel == NULL || channel[0] == '\0');
}

static bool llm_authorizer(const char *group_id, const claw_cap_descriptor_t *descriptor,
                           const claw_cap_call_context_t *ctx, void *user_ctx)
{
    (void)descriptor;
    (void)user_ctx;
    const char *channel = ctx != NULL ? ctx->channel : NULL;
    const uint32_t request_id = ctx != NULL ? ctx->request_id : 0;
    return ma_agent_authorize(channel, is_voice_request(channel, request_id), group_id);
}

static char *psram_alloc(size_t n)
{
    char *p = heap_caps_malloc(n, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    return p != NULL ? p : malloc(n);
}

/* The system-prompt block of a voice request: the fixed prompt plus the bounded entity snapshot
 * (D-06). Collected once per request. Any other request contributes nothing. */
static esp_err_t voice_context_collect(const claw_core_request_t *request, claw_core_context_t *out,
                                       void *user_ctx)
{
    static const char head[] = "\n\nThe home right now:\n";
    (void)user_ctx;
    if (request == NULL || out == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    memset(out, 0, sizeof(*out));
    if (!is_voice_request(request->source_channel, request->request_id)) {
        return ESP_ERR_NOT_FOUND;
    }
    const char *prompt = ma_agent_voice_prompt();
    const size_t plen = strlen(prompt);
    char *buf = psram_alloc(plen + sizeof(head) + SNAPSHOT_MAX + 1);
    if (buf == NULL) {
        return ESP_ERR_NO_MEM;
    }
    memcpy(buf, prompt, plen + 1);
    char *snap = buf + plen + sizeof(head) - 1;
    if (ma_ha_tools_snapshot_copy(snap, SNAPSHOT_MAX + 1) == ESP_OK && snap[0] != '\0') {
        memcpy(buf + plen, head, sizeof(head) - 1);   /* the snapshot already sits behind it */
    } else {
        buf[plen] = '\0';
    }
    out->kind = CLAW_CORE_CONTEXT_KIND_SYSTEM_PROMPT;
    out->content = buf;   /* the core frees it */
    return ESP_OK;
}

static void tool_line(uint32_t request_id, const ma_ha_line_t *line, void *ctx)
{
    (void)ctx;
    const uint32_t req = s_cur_req;
    if (req != 0 && request_id == req && line != NULL && s_cbs.on_tool != NULL) {
        s_cbs.on_tool(s_cur_turn, line, s_cbs.ctx);
    }
}

static int op_post(void *ctx, const char *text, uint32_t request_id)
{
    glue_t *g = ctx;
    claw_core_message_receipt_t receipt = {0};
    const claw_agent_mgr_root_input_t input = {
        .session_policy = CLAW_SESSION_POLICY_NOSAVE,   /* no saved session, no memory extraction */
        .user_text = text,
        .source_cap = "ma_agent",
        .source_channel = MA_AGENT_CHANNEL,
        .flags = 0,   /* RTR-06: no publish and no stage notice flag, ever */
        .request_id = request_id,
    };
    g->adopted = 0;
    note_voice_id(request_id);
    esp_err_t err = claw_agent_mgr_post_root_message(&input, POST_TIMEOUT_MS, &receipt);
    if (err == ESP_OK) {
        if (receipt.run_id != 0 && receipt.run_id != request_id) {
            note_voice_id(receipt.run_id);
            g->adopted = receipt.run_id;
        }
        return 0;
    }
    /* RESEARCH A13: fall back to an independent run and follow the id the manager chose. */
    uint32_t id = 0;
    s_posting = true;
    err = claw_agent_mgr_start_root_run_text(text, NULL, 0, POST_TIMEOUT_MS, &id);
    if (err == ESP_OK) {
        note_voice_id(id);
        g->adopted = id;
    }
    s_posting = false;
    return err == ESP_OK ? 0 : -1;
}

static int op_receive(void *ctx, uint32_t request_id, uint32_t wait_ms, ma_agent_resp_t *out)
{
    glue_t *g = ctx;
    memset(&g->resp, 0, sizeof(g->resp));
    if (claw_agent_mgr_receive_root_for(request_id, &g->resp, wait_ms) != ESP_OK) {
        return -1;
    }
    out->ok = g->resp.status == CLAW_CORE_RESPONSE_STATUS_OK;
    out->text = g->resp.text;
    out->error_message = g->resp.error_message;
    return 0;
}

static int op_cancel(void *ctx, uint32_t request_id)
{
    (void)ctx;
    return claw_agent_mgr_cancel_root_request(request_id) == ESP_OK ? 0 : -1;
}

static void op_free(void *ctx, ma_agent_resp_t *r)
{
    glue_t *g = ctx;
    (void)r;
    claw_core_response_free(&g->resp);
    memset(&g->resp, 0, sizeof(g->resp));
}

static const ma_agent_ops_t k_ops = {op_post, op_receive, op_cancel, op_free};

static void log_event(uint32_t req, uint32_t turn, const char *event, int code, uint32_t ms)
{
    ESP_LOGI(TAG, "MAAGENT req=%" PRIu32 " turn=%" PRIu32 " event=%s code=%d ms=%" PRIu32, req, turn, event, code,
             ms);
}

uint32_t ma_agent_voice_turn_of(uint32_t request_id)
{
    const uint32_t req = s_cur_req;
    return (request_id != 0 && req == request_id) ? s_cur_turn : 0;
}

static void publish_current(void)
{
    s_cur_turn = s_core.turn_id;
    s_cur_req = ma_agent_core_inflight_id(&s_core);
}

static void handle_submit(const q_item_t *it, uint32_t *post_ms)
{
    s_glue.adopted = 0;
    const ma_agent_err_t err = ma_agent_core_submit(&s_core, &k_ops, &s_glue, it->turn, it->text, now_ms());
    if (err != MA_AGENT_OK) {
        log_event(0, it->turn, "error", (int)err, 0);
        if (s_cbs.on_error != NULL) {
            s_cbs.on_error(it->turn, err, s_cbs.ctx);
        }
        return;
    }
    if (s_glue.adopted != 0) {
        ma_agent_core_adopt_id(&s_core, s_glue.adopted);
    }
    *post_ms = now_ms();
    publish_current();
    log_event(s_cur_req, it->turn, "post", 0, 0);
}

static void handle_cancel(uint32_t turn)
{
    const uint32_t req = s_cur_req;
    const uint32_t before = s_core.stats.cancelled;
    ma_agent_core_cancel(&s_core, &k_ops, &s_glue, turn);
    if (s_core.stats.cancelled != before) {
        log_event(req, turn, "cancel", 0, 0);
        publish_current();
        ma_ha_tools_request_end();
    }
}

static void worker_task(void *arg)
{
    (void)arg;
    uint32_t post_ms = 0;
    uint32_t seen_drained = 0;
    uint32_t seen_lost = 0;
    ma_agent_core_restart(&s_core, &k_ops, &s_glue);   /* a restarted worker drains what it left */
    for (;;) {
        q_item_t it;
        const bool busy = ma_agent_core_inflight_id(&s_core) != 0;
        if (xQueueReceive(s_q, &it, busy ? 0 : pdMS_TO_TICKS(IDLE_WAIT_MS)) == pdTRUE) {
            if (it.kind == Q_SUBMIT) {
                handle_submit(&it, &post_ms);
                free(it.text);
            } else {
                handle_cancel(it.turn);
            }
        }

        ma_agent_event_t ev;
        memset(&ev, 0, sizeof(ev));
        const uint32_t req = s_cur_req;
        if (ma_agent_core_step(&s_core, &k_ops, &s_glue, now_ms(), &ev)) {
            const uint32_t ms = now_ms() - post_ms;
            if (ev.reply) {
                log_event(req, ev.turn_id, "reply", 0, ms);
                if (s_cbs.on_reply != NULL) {
                    s_cbs.on_reply(ev.turn_id, ev.text, s_cbs.ctx);
                }
            } else {
                log_event(req, ev.turn_id, ev.err == MA_AGENT_ERR_TIMEOUT ? "cancel" : "error", (int)ev.err, ms);
                if (s_cbs.on_error != NULL) {
                    s_cbs.on_error(ev.turn_id, ev.err, s_cbs.ctx);
                }
            }
            ma_agent_core_release(&s_core, &k_ops, &s_glue);
            publish_current();
            ma_ha_tools_request_end();
        }
        if (s_core.stats.drained != seen_drained) {
            log_event(0, 0, "drain", (int)(s_core.stats.drained - seen_drained), 0);
            seen_drained = s_core.stats.drained;
        }
        if (s_core.stats.drain_lost != seen_lost) {
            ESP_LOGW(TAG, "MAAGENT req=0 turn=0 event=drain_lost code=%" PRIu32 " ms=0", s_core.stats.drain_lost);
            seen_lost = s_core.stats.drain_lost;
        }
    }
}

esp_err_t ma_agent_install_policy(void)
{
    if (s_policy) {
        return ESP_OK;
    }
    esp_err_t err = claw_cap_set_llm_authorizer(llm_authorizer, NULL);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "policy: authorizer %s", esp_err_to_name(err));
        return err;
    }
    err = app_claw_set_voice_context_hook(voice_context_collect, NULL);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "policy: context hook %s", esp_err_to_name(err));
        return err;
    }
    ma_ha_tools_set_observer(tool_line, NULL);
    s_policy = true;
    return ESP_OK;
}

esp_err_t ma_agent_register_ha_tools(const app_claw_config_t *config, const app_claw_storage_paths_t *paths)
{
    /* WR-02: the authorizer goes in before the group is registered, so no channel ever sees
     * cap_ha_tools without the per-channel policy. A failure fails app_claw_start (fatal in main). */
    esp_err_t err = ma_agent_install_policy();
    if (err != ESP_OK) {
        return err;
    }
    return ma_ha_tools_app_register(config, paths);
}

esp_err_t ma_agent_start(const ma_agent_cbs_t *cbs)
{
    if (s_started) {
        return ESP_ERR_INVALID_STATE;
    }
    if (cbs == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    /* The policy goes in before the worker can post anything (normally it already is: WR-02). */
    esp_err_t err = ma_agent_install_policy();
    if (err != ESP_OK) {
        return err;
    }
    s_cbs = *cbs;
    ma_agent_core_init(&s_core, RECEIVE_WAIT_MS);
    s_q = xQueueCreate(QUEUE_LEN, sizeof(q_item_t));
    if (s_q == NULL) {
        return ESP_ERR_NO_MEM;
    }

    BaseType_t created = pdFAIL;
#if CONFIG_FREERTOS_TASK_CREATE_ALLOW_EXT_MEM
    created = xTaskCreatePinnedToCoreWithCaps(worker_task, "ma_agent", WORKER_STACK, NULL, WORKER_PRIO, NULL,
                                              tskNO_AFFINITY, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
#endif
    if (created != pdPASS) {
        created = xTaskCreate(worker_task, "ma_agent", WORKER_STACK, NULL, WORKER_PRIO, NULL);
    }
    if (created != pdPASS) {
        ESP_LOGE(TAG, "start: no task");
        return ESP_ERR_NO_MEM;
    }
    s_started = true;
    return ESP_OK;
}

esp_err_t ma_agent_submit(uint32_t turn_id, const char *text)
{
    if (!s_started) {
        return ESP_ERR_INVALID_STATE;
    }
    if (text == NULL || text[0] == '\0') {
        return ESP_ERR_INVALID_ARG;
    }
    const size_t n = strlen(text) + 1;
    char *copy = psram_alloc(n);
    if (copy == NULL) {
        return ESP_ERR_NO_MEM;
    }
    memcpy(copy, text, n);
    const q_item_t it = {.kind = Q_SUBMIT, .turn = turn_id, .text = copy};
    if (xQueueSend(s_q, &it, 0) != pdTRUE) {
        free(copy);
        return ESP_ERR_TIMEOUT;
    }
    return ESP_OK;
}

void ma_agent_cancel(uint32_t turn_id)
{
    if (!s_started) {
        return;
    }
    const q_item_t it = {.kind = Q_CANCEL, .turn = turn_id, .text = NULL};
    if (xQueueSend(s_q, &it, 0) != pdTRUE) {
        ESP_LOGW(TAG, "MAAGENT req=0 turn=%" PRIu32 " event=cancel_dropped code=0 ms=0", turn_id);   /* the 16 s backstop still ends it */
    }
}

static void scrub(void *p, size_t n)
{
    volatile uint8_t *b = p;
    while (n-- > 0) {
        *b++ = 0;
    }
}

ma_agent_ready_t ma_agent_ready(void)
{
    app_config_t *cfg = heap_caps_calloc(1, sizeof(*cfg), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (cfg == NULL) {
        cfg = calloc(1, sizeof(*cfg));
    }
    if (cfg == NULL) {
        return MA_AGENT_NOT_READY_NO_KEY;
    }
    ma_agent_ready_t ready = MA_AGENT_NOT_READY_NO_KEY;
    if (app_config_load(cfg) == ESP_OK) {
        ready = ma_agent_readiness(cfg->llm_api_key, cfg->llm_endpoint_provider);
    }
    scrub(cfg, sizeof(*cfg));   /* the key never outlives this call */
    free(cfg);
    return ready;
}
