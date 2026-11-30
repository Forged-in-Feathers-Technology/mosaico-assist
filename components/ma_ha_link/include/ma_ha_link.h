/*
 * ma_ha_link: the link to Home Assistant. Two parts: the persistent session (HA-01, plan 02-08)
 * and Test connection (CFG-02, CFG-03, plan 02-12).
 *
 * PERSISTENT SESSION. One authenticated WebSocket to Home Assistant for the life of the device,
 * opened when Wi-Fi is up and the settings are present, reconnected with its own backoff,
 * held after a rejected token until the settings change, and stepped aside while a Test
 * connection runs. The state machine is ma_ha_link_core.c (host tested); the pure core types are
 * in ma_ha_link_core.h. Nothing here logs a token, a URL, a host, a path or text Home Assistant
 * sent. Consumers copy anything they keep: every pointer handed to a callback is valid only
 * during the call.
 *
 * TEST CONNECTION.
 * A test is one short-lived run in its own task: a REST pre-flight without redirects, then one
 * WebSocket session (auth, auth/current_user, assist_pipeline/pipeline/list), then everything is
 * closed. It never writes NVS. The token is read from ma_ha_cfg only when none is given, lives in
 * a heap buffer for the run and is scrubbed afterwards. Nothing here logs a token, a URL, a host
 * or a path.
 */
#pragma once

#include <stdbool.h>

#include "esp_err.h"
#include "ma_ha_link_core.h"
#include "ma_ha_link_sat.h"
#include "ma_ha_proto.h"
#include "ma_ha_test_core.h"

#ifdef __cplusplus
extern "C" {
#endif

/* ---- persistent session ---------------------------------------------------------------- */

typedef struct {
    /* Called on the link task for every change of status, and once with the first status. */
    void (*on_status)(ma_ha_link_status_t status, void *ctx);
    /* Called on the link task with the parsed message and the raw JSON of that message (so a
     * consumer can run ma_ha_parse_conversation on a conversation result). Only results and
     * events of commands this consumer sent are delivered; both pointers die with the call. */
    void (*on_message)(const ma_ha_msg_t *msg, const char *json, size_t len, void *ctx);
    /* HA-06: a new prompt in HA's question helper (non-empty, at most 255 bytes, NUL-terminated).
     * Called on the link task; the pointer dies with the call, so copy and post. NULL: ignored. */
    void (*on_question)(const char *prompt, void *ctx);
    void *ctx;
} ma_ha_link_cbs_t;

/*
 * Create the link task and its buffers once and start connecting as soon as Wi-Fi and the
 * settings allow. Call once, after ma_ha_cfg_init() and wifi_manager_init(). Returns
 * ESP_ERR_INVALID_STATE when already started, ESP_ERR_NO_MEM when a buffer or the task cannot
 * be allocated. Brackets itself with ma_mem_mark ha.pre / ha.post, and the first wss connect
 * with tls.pre / tls.post.
 */
esp_err_t ma_ha_link_start(const ma_ha_link_cbs_t *cbs);

/* The last status the link reported (UNCONFIGURED before start). */
ma_ha_link_status_t ma_ha_link_status(void);

/*
 * Commands. Each returns ESP_ERR_INVALID_STATE unless the status is UP and nothing is sent
 * then; ESP_ERR_NO_MEM when 16 commands are already in flight; ESP_ERR_INVALID_ARG for a NULL
 * text; ESP_ERR_INVALID_SIZE when the message does not fit; ESP_FAIL when the socket refused it.
 * out_id receives the id the answers and events are routed by (a run command's id is also the
 * subscription id for ma_ha_link_send_unsubscribe).
 *   run_stt        assist_pipeline/run, stt only, 16 kHz, timeout 20; the pipeline field is
 *                  omitted when the preferred pipeline is used (D-15)
 *   conversation   step 1: conversation/process with the pipeline's language, addressed to
 *                  MA_HA_BUILTIN_AGENT (conversation.home_assistant) whatever engine the pipeline
 *                  uses, so a miss is no_intent_match (D-18)
 *   conversation_to  step 2 (D-02): the same call to agent_id, with conversation_id_or_null added
 *                  only when it is non-empty; text and agent_id must be non-empty (else
 *                  ESP_ERR_INVALID_ARG). Its result reaches the consumer by command id like step 1
 *   run_tts        assist_pipeline/run, tts only
 */
esp_err_t ma_ha_link_send_run_stt(uint32_t *out_id);
esp_err_t ma_ha_link_send_conversation(const char *text, uint32_t *out_id);
esp_err_t ma_ha_link_send_conversation_to(const char *text, const char *agent_id,
                                          const char *conversation_id_or_null, uint32_t *out_id);
esp_err_t ma_ha_link_send_run_tts(const char *text, uint32_t *out_id);
esp_err_t ma_ha_link_send_unsubscribe(uint32_t subscription_id);

/*
 * The Automatic agent (D-09): copy into out the pipeline's conversation engine when it is not the
 * built-in one, else the first cached conversation agent (the cache is filled at every link-up).
 * It never returns conversation.home_assistant. ESP_ERR_NOT_FOUND when there is none (or the link
 * was never started), ESP_ERR_INVALID_SIZE when it does not fit in cap (out is then ""),
 * ESP_ERR_INVALID_ARG for a NULL out or cap 0.
 */
esp_err_t ma_ha_link_auto_agent(char *out, size_t cap);

/* The first cached conversation agent HA listed (never conversation.home_assistant, the pipeline's
 * engine is not consulted): what brain "ha" with no agent chosen addresses (review WR-03). Same
 * return codes as ma_ha_link_auto_agent. */
esp_err_t ma_ha_link_first_agent(char *out, size_t cap);

/* One binary audio frame: the handler id from the run-start event, then samples s16le mono
 * 16 kHz (at most 4096 samples). send_end sends the end-of-audio frame (the handler byte alone). */
esp_err_t ma_ha_link_send_audio(uint8_t handler, const int16_t *pcm, size_t samples);
esp_err_t ma_ha_link_send_end(uint8_t handler);

/*
 * Step aside for a Test connection (CFG-02): close the live session, report HA_DOWN once and make
 * no connect attempt until ma_ha_link_resume(). ma_ha_link_pause() returns once the link task has
 * closed the session (ESP_ERR_TIMEOUT if it did not within 3 s; the pause still takes effect),
 * ESP_OK at once when the link was never started. Not for a link callback (it would wait on
 * itself). ma_ha_link_resume() reconnects at attempt 0. Both are safe before start.
 */
esp_err_t ma_ha_link_pause(void);
void ma_ha_link_resume(void);

/* HA-06: write the answer of a question into HA's answer helper. text may be empty (no answer, D-04)
 * and NULL reads as empty. ESP_ERR_INVALID_STATE unless the status is UP; ESP_ERR_NO_MEM when 16
 * commands are in flight; ESP_ERR_INVALID_SIZE when it does not fit; ESP_FAIL when the socket refused
 * it. The text is scrubbed from the link's buffer after the send and is never logged. */
esp_err_t ma_ha_link_send_answer(const char *text);

/* The setters of ma_ha_link_sat.h, safe where the face headers are in scope (main.c, the presence glue):
 *   ma_ha_link_set_satellite_name, ma_ha_link_satellite_discovered, ma_ha_link_set_occupancy
 *   and the camera-switch hook ma_ha_link_set_control_hook. */

/* Copy the configured base URL (for the TTS rebase). False when none is stored or it does not
 * fit in cap; out is then "". */
bool ma_ha_link_get_base_url(char *out, size_t cap);

/* ---- Test connection ------------------------------------------------------------------- */

/*
 * Start one Test connection against url (a base URL). token_or_NULL: a pasted token; NULL or ""
 * means the stored one, which is used only when url names the same origin as one of the two saved
 * addresses (ma_ha_token_usable_for); for any other url it reads as "none stored" (CR-01). Returns:
 *   ESP_OK                 started (the result is state RUNNING until it finishes)
 *   ESP_ERR_INVALID_STATE  a test is already running (the route answers 409); nothing started
 *   ESP_ERR_INVALID_ARG    the URL is not a valid base URL
 *   ESP_ERR_NOT_FOUND      no token given and none usable for this url
 *   ESP_ERR_NO_MEM         the session or its task could not be allocated
 */
esp_err_t ma_ha_link_test_start(const char *url, const char *token_or_NULL);

/*
 * Copy the current result into *out (state IDLE before the first test, RUNNING while one runs,
 * DONE afterwards; the previous result stays until the next test starts). Returns true when
 * state is DONE. *out is about 4.7 KB: not for a small task stack.
 */
bool ma_ha_link_test_result(ma_ha_test_result_t *out);

#ifdef __cplusplus
}
#endif
