/*
 * ma_ha_proto: the Home Assistant wire contract, pure C (no IDF header, no logging).
 *
 * Design B (spike 03) is the only turn shape: an STT-only assist_pipeline/run, a
 * conversation/process request, then a TTS-only assist_pipeline/run. This component builds the
 * JSON the device sends, parses what Home Assistant sends back, frames the PCM, validates and
 * rebases URLs, maps Test-connection failures to a cause and schedules reconnects. It opens no
 * socket and holds no state. Host test: tools/ci/test_ma_ha_proto_host.py.
 *
 * Sizes are counted in UTF-8 bytes. Text handed to a builder is kept byte for byte (UTF-8
 * stays, the JSON layer escapes it); only the face captions are sanitised (ma_face).
 *
 * The token is only ever written into the buffer the caller passes to ma_ha_build_auth().
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ---- limits ---------------------------------------------------------------------------- */

#define MA_HA_JSON_MAX        16384  /* longest HA JSON message the parsers accept, in bytes */
#define MA_HA_TEXT_MAX        1024   /* text and speech fields, with the terminating NUL */
#define MA_HA_URL_MAX         2049   /* speech URL, with the terminating NUL (2048 chars) */
#define MA_HA_MIME_MAX        48
#define MA_HA_ERROR_CODE_MAX  32
#define MA_HA_VERSION_MAX     24
#define MA_HA_PIPELINES_MAX   16
#define MA_HA_BASE_URL_MAX    200    /* longest base URL ma_ha_url_validate accepts, in chars */
#define MA_HA_HOST_MAX        (MA_HA_BASE_URL_MAX + 1)

/* Negative return codes of the parsers. */
#define MA_HA_ERR_PARSE   (-1)   /* malformed, not an object, missing a required field */
#define MA_HA_ERR_RANGE   (-2)   /* input empty or longer than MA_HA_JSON_MAX */
#define MA_HA_ERR_FIELD   (-3)   /* an id or a url does not fit its field (never cut) */
#define MA_HA_ERR_FAILED  (-4)   /* a well-formed result with success:false */

/* ---- builders ---------------------------------------------------------------------------
 * Each writes one NUL-terminated JSON object into `out` and returns its length, or -1 when it
 * does not fit in `cap` bytes (or an argument is NULL / unusable). A NULL or empty pipeline id
 * is omitted from the message: Home Assistant then uses its preferred pipeline (D-15).
 */
int ma_ha_build_auth(char *out, size_t cap, const char *token);
int ma_ha_build_current_user(char *out, size_t cap, uint32_t id);
int ma_ha_build_pipeline_list(char *out, size_t cap, uint32_t id);
/* start_stage stt, end_stage stt, input {sample_rate} and nothing else, plus timeout. */
int ma_ha_build_run_stt(char *out, size_t cap, uint32_t id, const char *pipeline_or_null,
                        uint32_t sample_rate, uint32_t timeout_s);
/* conversation/process. language and agent_id are omitted when NULL or empty. */
int ma_ha_build_conversation(char *out, size_t cap, uint32_t id, const char *text,
                             const char *language_or_null, const char *agent_id_or_null);
/* start_stage tts, end_stage tts, input {text}, plus timeout. */
int ma_ha_build_run_tts(char *out, size_t cap, uint32_t id, const char *pipeline_or_null,
                        const char *text, uint32_t timeout_s);
int ma_ha_build_unsubscribe(char *out, size_t cap, uint32_t id, uint32_t subscription_id);
int ma_ha_build_ping(char *out, size_t cap, uint32_t id);

/* ---- parser ---------------------------------------------------------------------------- */

typedef enum {
    MA_HA_MSG_AUTH_REQUIRED,
    MA_HA_MSG_AUTH_OK,
    MA_HA_MSG_AUTH_INVALID,
    MA_HA_MSG_RESULT,
    MA_HA_MSG_EVENT,
    MA_HA_MSG_PONG,
    MA_HA_MSG_UNKNOWN,
} ma_ha_msg_kind_t;

typedef enum {
    MA_HA_EV_RUN_START,
    MA_HA_EV_STT_START,
    MA_HA_EV_STT_VAD_START,
    MA_HA_EV_STT_VAD_END,
    MA_HA_EV_STT_END,
    MA_HA_EV_INTENT_OTHER,   /* intent-start, intent-progress, intent-end */
    MA_HA_EV_TTS_START,
    MA_HA_EV_TTS_END,
    MA_HA_EV_RUN_END,
    MA_HA_EV_ERROR,
    MA_HA_EV_OTHER,
} ma_ha_event_kind_t;

typedef struct {
    ma_ha_msg_kind_t kind;
    ma_ha_event_kind_t event;           /* valid when kind == MA_HA_MSG_EVENT */
    uint32_t id;                        /* result, event and pong; 0 for auth messages */
    bool success;                       /* result */
    bool text_truncated;                /* text was cut at a UTF-8 boundary to fit */
    uint8_t handler_id;                 /* run-start: stt_binary_handler_id; 0 when null/absent */
    char error_code[MA_HA_ERROR_CODE_MAX];  /* result error.code, event error data.code */
    char ha_version[MA_HA_VERSION_MAX]; /* auth_ok */
    char text[MA_HA_TEXT_MAX];          /* stt-end stt_output.text */
    char url[MA_HA_URL_MAX];            /* tts-end tts_output.url */
    char mime[MA_HA_MIME_MAX];          /* tts-end tts_output.mime_type */
} ma_ha_msg_t;                          /* about 3.2 KB: not for a small task stack */

/*
 * Parse one HA WebSocket text message (len bytes, no NUL needed; never read past len).
 * Returns 0 and fills *out, or a negative MA_HA_ERR_*. Rejects len 0, len over MA_HA_JSON_MAX,
 * a message that is not a JSON object, one without a string "type", an event/result without a
 * numeric id, a run-start whose handler id is a number outside 1..255, and an id or url that
 * does not fit its field. Free text (stt text) is cut at a UTF-8 boundary and flagged;
 * error_code, ha_version and mime are cut without a flag.
 */
int ma_ha_parse(const char *json, size_t len, ma_ha_msg_t *out);

/* conversation/process result. */
typedef struct {
    char response_type[24];       /* action_done, query_answer, error, ... */
    char code[32];                /* response.data.code, e.g. no_valid_targets; "" when absent */
    char conversation_id[64];
    char speech[MA_HA_TEXT_MAX];  /* response.speech.plain.speech; "" when absent */
    bool speech_truncated;        /* speech was cut at a UTF-8 boundary to fit */
} ma_conv_result_t;

/*
 * Parse a conversation/process answer. json is either the whole result message
 * ({"id":..,"type":"result","success":true,"result":{...}}) or just the result object. Returns 0,
 * MA_HA_ERR_FAILED for success:false, or another negative MA_HA_ERR_*. A conversation_id that
 * does not fit is an error, never cut.
 */
int ma_ha_parse_conversation(const char *json, size_t len, ma_conv_result_t *out);

/* ---- audio frames ---------------------------------------------------------------------- */

/* Binary WebSocket frame: the handler byte, then s16le PCM (length 1 + 2 x samples). Returns
 * the length, or 0 when it does not fit in cap or an argument is unusable. */
size_t ma_ha_pcm_frame(uint8_t *out, size_t cap, uint8_t handler, const int16_t *pcm,
                       size_t samples);
/* The end-of-audio frame: the handler byte alone (1 byte). Returns 1, or 0 when cap is 0. */
size_t ma_ha_end_frame(uint8_t *out, size_t cap, uint8_t handler);

/* ---- URL rules ------------------------------------------------------------------------- */

typedef struct {
    bool tls;                      /* https */
    uint16_t port;                 /* 0 when the URL names none */
    char host[MA_HA_HOST_MAX];     /* as written, IPv6 literals keep their brackets */
} ma_ha_url_t;

/*
 * A base URL: scheme http or https (any case), a host, an optional port 1..65535, no userinfo,
 * no query or fragment, no path beyond "/", at most MA_HA_BASE_URL_MAX characters, no control
 * characters, spaces or backslashes. Fills *parts when non-NULL.
 */
bool ma_ha_url_validate(const char *url, ma_ha_url_t *parts);

/*
 * Rebase a TTS URL onto the configured base (port of spike 03 fetch_target). Only the path and
 * query of the speech URL are used, always on base_url's scheme and authority; a URL that names
 * another host or port is rewritten and *rebased is set. Returns false (out untouched or
 * empty) for: a NULL or empty url, more than 2048 characters, a scheme other than none, http or
 * https, a path that does not start with "/", a backslash in the path, userinfo, a malformed
 * port, a base that fails ma_ha_url_validate, or an output that does not fit in cap.
 * `rebased` may be NULL.
 */
bool ma_tts_rebase(const char *speech_url, const char *base_url, char *out, size_t cap,
                   bool *rebased);

#ifdef __cplusplus
}
#endif
