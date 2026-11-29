/*
 * ma_agent: the voice channel into the on-device ESP-Claw root agent (RTR-03, RTR-06). The voice
 * service hands over the transcript Home Assistant could not answer; the final reply text of that
 * one request comes back through on_reply, and every Home Assistant tool call of the request comes
 * back through on_tool as one face line (UI-03, D-08).
 *
 * Nothing here persists the conversation (no ESP-Claw session, no memory extraction), nothing
 * publishes a stage notice, and the capability policy is voice-only: the agent may use the Home
 * Assistant tool group and web search and nothing else while a voice request runs (D-14).
 *
 * All callbacks run on the ma_agent worker task. Call ma_agent_start once, after app_claw_start.
 */
#pragma once

#include <stdint.h>

#include "esp_err.h"
#include "ma_agent_core.h"
#include "ma_ha_tools_line.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    void (*on_reply)(uint32_t turn_id, const char *text, void *ctx);          /* text valid during the call */
    void (*on_error)(uint32_t turn_id, ma_agent_err_t err, void *ctx);
    void (*on_tool)(uint32_t turn_id, const ma_ha_line_t *line, void *ctx);   /* line valid during the call */
    void *ctx;
} ma_agent_cbs_t;

/* Creates the worker, installs the authorizer, the voice context hook and the tool observer. */
esp_err_t ma_agent_start(const ma_agent_cbs_t *cbs);

/* Queue one request for turn_id. Never blocks; ESP_ERR_INVALID_STATE before a successful start. */
esp_err_t ma_agent_submit(uint32_t turn_id, const char *text);

/* Cancel turn_id when it is the request in flight. Never blocks, any task. */
void ma_agent_cancel(uint32_t turn_id);

/* MA_AGENT_NOT_READY_NO_KEY when the LLM page has no usable key for voice (D-10, RTR-04). */
ma_agent_ready_t ma_agent_ready(void);

#ifdef __cplusplus
}
#endif
