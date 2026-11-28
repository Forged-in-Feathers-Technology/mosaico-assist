/*
 * ma_ha_link: the link to Home Assistant. This part: Test connection (CFG-02, CFG-03). Plan
 * 02-08 adds the persistent session to this header and must pause it while a test runs.
 *
 * A test is one short-lived run in its own task: a REST pre-flight without redirects, then one
 * WebSocket session (auth, auth/current_user, assist_pipeline/pipeline/list), then everything is
 * closed. It never writes NVS. The token is read from ma_ha_cfg only when none is given, lives in
 * a heap buffer for the run and is scrubbed afterwards. Nothing here logs a token, a URL, a host
 * or a path.
 */
#pragma once

#include <stdbool.h>

#include "esp_err.h"
#include "ma_ha_test_core.h"

#ifdef __cplusplus
extern "C" {
#endif

/*
 * Start one Test connection against url (a base URL). token_or_NULL: a pasted token; NULL or ""
 * means the stored one. Returns:
 *   ESP_OK                 started (the result is state RUNNING until it finishes)
 *   ESP_ERR_INVALID_STATE  a test is already running (the route answers 409); nothing started
 *   ESP_ERR_INVALID_ARG    the URL is not a valid base URL
 *   ESP_ERR_NOT_FOUND      no token given and none stored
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
