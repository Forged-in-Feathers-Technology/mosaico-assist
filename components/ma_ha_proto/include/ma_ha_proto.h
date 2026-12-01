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

/* The id of Home Assistant's built-in intent engine (conversation/const.py HOME_ASSISTANT_AGENT).
 * Step 1 of every turn addresses it whatever engine the pipeline uses (D-18), so that a miss is
 * reported as no_intent_match. It is also the one agent the agent list never offers (D-09). */
#define MA_HA_BUILTIN_AGENT   "conversation.home_assistant"

/* ---- limits ---------------------------------------------------------------------------- */

#define MA_HA_JSON_MAX        16384  /* longest HA JSON message the parsers accept, in bytes */
#define MA_HA_TEXT_MAX        1024   /* text and speech fields, with the terminating NUL */
#define MA_HA_URL_MAX         2049   /* speech URL, with the terminating NUL (2048 chars) */
#define MA_HA_MIME_MAX        48
#define MA_HA_ERROR_CODE_MAX  32
#define MA_HA_VERSION_MAX     24
#define MA_HA_PIPELINES_MAX   16
#define MA_HA_AGENTS_MAX      8      /* cached conversation agents: a RAM bound (8 x 128 bytes) */
#define MA_HA_BASE_URL_MAX    200    /* longest base URL ma_ha_url_validate accepts, in chars */
#define MA_HA_HOST_MAX        (MA_HA_BASE_URL_MAX + 1)
#define MA_HA_STATE_MAX       256    /* an entity state kept by the entity parser, with the NUL */
#define MA_HA_SUB_ENTITIES_MAX 8     /* most entity ids one subscribe_entities carries */
#define MA_HA_SAT_NAME_MAX    32     /* longest device name the satellite template accepts */

/* The two input_text helpers of the question bridge (D-21). The ids are fixed: two devices in one
 * home would both answer one question (documented, post-v1). */
#define MA_HA_QUESTION_ENTITY "input_text.mosaico_question"
#define MA_HA_ANSWER_ENTITY   "input_text.mosaico_answer"
#define MA_HA_INPUT_TEXT_MAX  255    /* longest value written to a helper, in UTF-8 bytes */

/* Satellite discovery (D-22): the template rendered at every link-up, and again every
 * MA_LINK_SAT_RETRY_MS while it found nothing (HA never re-renders it). __NAME__ is replaced by the
 * device name; the text is the same as SATELLITE_TEMPLATE of spikes/common/ha_guard.py (a test
 * compares them) so the probe guard and the device cannot drift apart. */
#define MA_HA_SAT_NAME_SLOT   "__NAME__"
#define MA_HA_SAT_TEMPLATE \
    "{% set ns = namespace(ids=[]) %}" \
    "{% for e in integration_entities('wyoming') %}" \
    "{% if e.startswith('assist_satellite.') and device_attr(device_id(e), 'name') == '__NAME__' %}" \
    "{% set ns.ids = ns.ids + [e] %}{% endif %}{% endfor %}{{ ns.ids | join(',') }}"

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
/* {"id":N,"type":"conversation/agent/list","language":"<lang>"}; language is omitted when NULL or
 * empty (D-09). */
int ma_ha_build_agent_list(char *out, size_t cap, uint32_t id, const char *language_or_null);
/* start_stage stt, end_stage stt, input {sample_rate} and nothing else, plus timeout. */
int ma_ha_build_run_stt(char *out, size_t cap, uint32_t id, const char *pipeline_or_null,
                        uint32_t sample_rate, uint32_t timeout_s);
/* conversation/process. language, agent_id, conversation_id and satellite_id are omitted when NULL
 * or empty. conversation_id carries a chat across turns (D-07). satellite_id attributes the request
 * to this device's assist_satellite so Home Assistant timers reach it (D-22). */
int ma_ha_build_conversation(char *out, size_t cap, uint32_t id, const char *text,
                             const char *language_or_null, const char *agent_id_or_null,
                             const char *conversation_id_or_null, const char *satellite_id_or_null);
/* start_stage tts, end_stage tts, input {text}, plus timeout. */
int ma_ha_build_run_tts(char *out, size_t cap, uint32_t id, const char *pipeline_or_null,
                        const char *text, uint32_t timeout_s);
int ma_ha_build_unsubscribe(char *out, size_t cap, uint32_t id, uint32_t subscription_id);
/*
 * {"id":N,"type":"call_service","domain":D,"service":S,"target":{"entity_id":E}} plus, when
 * value_or_null is not NULL, "service_data":{"value":V}. The only calls the device may make are
 * input_text.set_value on MA_HA_ANSWER_ENTITY (value required, an empty string is a value; a value
 * over MA_HA_INPUT_TEXT_MAX bytes is cut on a UTF-8 boundary) and input_boolean.turn_on or turn_off
 * on a valid input_boolean entity id (no value). Anything else builds nothing (-1): this is the one
 * place that bounds what the device can write to Home Assistant (T-04-20, PRES-02).
 */
int ma_ha_build_call_service(char *out, size_t cap, uint32_t id, const char *domain, const char *service,
                             const char *entity_id, const char *value_or_null);
/* {"id":N,"type":"subscribe_entities","entity_ids":[...]}: 1 to MA_HA_SUB_ENTITIES_MAX valid entity
 * ids, else -1. */
int ma_ha_build_subscribe_entities(char *out, size_t cap, uint32_t id, const char *const *entity_ids,
                                   size_t n);
/* Is name a device name the satellite template accepts: ^[A-Za-z0-9 _-]{1,32}$ */
bool ma_ha_sat_name_valid(const char *name);
/* {"id":N,"type":"render_template","template":T,"timeout":5} with MA_HA_SAT_TEMPLATE and the name
 * substituted. A name outside ^[A-Za-z0-9 _-]{1,32}$ builds nothing (-1). */
int ma_ha_build_render_template(char *out, size_t cap, uint32_t id, const char *device_name);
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
    MA_HA_EV_ENTITIES,       /* subscribe_entities event: no "type", an object a or c or an array r */
    MA_HA_EV_TEMPLATE,       /* render_template event: no "type", a result or an error */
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

/* assist_pipeline/pipeline/list result. */
typedef struct {
    char id[64];
    char name[64];
    char language[16];
    char conversation_engine[64];
    char conversation_language[16];
} ma_ha_pipeline_t;

typedef struct {
    ma_ha_pipeline_t pipelines[MA_HA_PIPELINES_MAX];
    size_t count;          /* entries kept */
    unsigned dropped;      /* entries over MA_HA_PIPELINES_MAX, without a usable id, or with a field too long */
    char preferred[64];    /* preferred_pipeline; "" when absent or too long for the field */
} ma_ha_pipeline_list_t;   /* about 4.6 KB */

/*
 * Parse a pipeline/list answer (the whole result message or just its result object). Returns 0,
 * MA_HA_ERR_FAILED for success:false, or another negative MA_HA_ERR_*. An entry with a field
 * that does not fit is dropped and counted, never cut: a shortened id would select the wrong
 * pipeline. A missing name or language is "" (the id alone is enough to select).
 */
int ma_ha_parse_pipeline_list(const char *json, size_t len, ma_ha_pipeline_list_t *out);

/* conversation/agent/list result (D-09). Home Assistant gives no flag that says "AI agent", so the
 * list is every agent except MA_HA_BUILTIN_AGENT (RESEARCH Pattern 7, A9). */
typedef struct {
    char id[64];     /* never cut: an id over 63 bytes is dropped */
    char name[64];   /* cut on a UTF-8 boundary to 63 bytes */
} ma_ha_agent_t;

typedef struct {
    size_t count;      /* entries kept, in Home Assistant's order */
    bool truncated;    /* more than MA_HA_AGENTS_MAX usable agents were listed */
    ma_ha_agent_t agents[MA_HA_AGENTS_MAX];
} ma_ha_agent_list_t;  /* about 1 KB */

/*
 * Parse an agent/list answer (the whole result message or just its result object). Returns 0,
 * MA_HA_ERR_FAILED for success:false, or another negative MA_HA_ERR_*; *out is empty on any error.
 * MA_HA_BUILTIN_AGENT is dropped. An entry whose id is missing, not a string, empty or longer than
 * 63 bytes is dropped, never cut (a shortened id would address the wrong agent). A ninth usable
 * entry sets truncated instead of overwriting; the first usable agent is always at index 0.
 */
int ma_ha_parse_agent_list(const char *json, size_t len, ma_ha_agent_list_t *out);

/* ---- entity and template events (D-20, D-21, D-22) --------------------------------------- */

/* One entity state from a subscribe_entities event. initial: from the snapshot ("a"); removed: from
 * "r" (state is ""). Both strings live only during the call; the state is cut on a UTF-8 boundary
 * to MA_HA_STATE_MAX - 1 bytes. */
typedef void (*ma_ha_entity_cb_t)(void *ctx, const char *entity_id, const char *state, bool initial,
                                  bool removed);

/*
 * Parse one subscribe_entities event message (the whole WebSocket message). Calls cb for every
 * snapshot entry ("a": {entity: {"s": state}}), every change that carries a new state ("c":
 * {entity: {"+": {"s": state}}}) and every removal ("r": [entity...]); an attribute-only change and
 * the "-" key are ignored (the live shape of plan 04-01). An entity id that does not fit
 * MA_HA_ENTITY_ID_CAP is skipped. Returns the number of cb calls (0 or more), or a negative
 * MA_HA_ERR_*.
 */
int ma_ha_parse_entities_event(const char *json, size_t len, ma_ha_entity_cb_t cb, void *ctx);

/*
 * Parse one render_template event message (the whole WebSocket message): copies event.result into
 * result (cap bytes with the NUL). Returns 0; MA_HA_ERR_FIELD when it does not fit (never cut: a
 * cut id list could read as one id); MA_HA_ERR_FAILED for a template error event; MA_HA_ERR_PARSE
 * for anything else (including a result that is not a string).
 */
int ma_ha_parse_template_event(const char *json, size_t len, char *result, size_t cap);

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
 * Do two base URLs name the same origin? Both must pass ma_ha_url_validate. Scheme and host are
 * compared case-insensitively, a missing port is the scheme default (80 or 443) and a trailing
 * "/" does not matter. False when either URL is NULL, empty or invalid. Used to decide whether
 * the stored token may be sent to a URL (CR-01): only to the stored origin.
 */
bool ma_ha_url_same(const char *a, const char *b);

/*
 * May the stored token go to url? Only when url names the same origin (ma_ha_url_same) as one of
 * the two stored addresses, local or remote. NULL or "" slots never match. Used by Test
 * connection when the request carries no token (CR-01 follow-up: one token bound to two slots).
 */
bool ma_ha_token_usable_for(const char *url, const char *local, const char *remote);

/*
 * Must a save erase the stored token? old_local and old_remote are the stored addresses;
 * new_local and new_remote are the addresses the save sets, NULL for a slot it does not touch;
 * new_token says the save carries a new token (then nothing is erased: the token is replaced).
 * A slot set to an origin that matches neither stored address, without a new token, erases the
 * token (CR-01: it is never kept for an origin the user did not paste it for). Setting a slot to
 * "" adds no origin and keeps it. Switching the active slot touches no address, so it never
 * erases.
 */
bool ma_ha_token_must_clear(const char *old_local, const char *old_remote, const char *new_local,
                            const char *new_remote, bool new_token);

/* Longest entity id the validator below accepts, with the terminating NUL (equals
 * MA_HA_CFG_ENTITY_CAP of ma_ha_cfg.h). */
#define MA_HA_ENTITY_ID_CAP 128

/*
 * Is id a Home Assistant entity id of the form ^[a-z_]+\.[a-z0-9_]+$, shorter than
 * MA_HA_ENTITY_ID_CAP, whose domain (the part before the dot) is one of the n_domains strings of
 * domains? n_domains 0 accepts any domain. NULL, "" and every other shape are false; an empty
 * setting is the caller's business (the settings page allows it, this does not). Shared by the
 * settings POST and the link (T-04-13).
 */
bool ma_ha_entity_id_valid(const char *id, const char *const *domains, size_t n_domains);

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

/* "ws://host[:port]/api/websocket" (wss for https). Returns the length or -1 if it does not fit. */
int ma_ha_ws_url(const ma_ha_url_t *base, char *out, size_t cap);

/* Does the TTS content type agree with the extension of the URL path (query and fragment
 * ignored, case-insensitive)? audio/mpeg and audio/mp3 with .mp3; audio/wav, audio/x-wav,
 * audio/wave and audio/vnd.wave with .wav. Anything else, or a mismatch, is false. */
bool ma_ha_mime_matches_ext(const char *mime, const char *path);

/* ---- Test-connection causes (CFG-02, D-13, D-14, D-17) ---------------------------------- */

/* IDF and mbedTLS values mirrored as plain integers so this core includes no IDF header. Plan
 * 02-12 adds _Static_assert checks against the pinned tree. Values are from the local IDF
 * checkout (a different commit than the pinned one). */
/* components/esp-tls/esp_tls_errors.h */
#define MA_HA_ESP_ERR_ESP_TLS_BASE                    0x8000
#define MA_HA_ESP_ERR_TLS_CANNOT_RESOLVE_HOSTNAME     (MA_HA_ESP_ERR_ESP_TLS_BASE + 0x01)
#define MA_HA_ESP_ERR_TLS_CANNOT_CREATE_SOCKET        (MA_HA_ESP_ERR_ESP_TLS_BASE + 0x02)
#define MA_HA_ESP_ERR_TLS_FAILED_CONNECT_TO_HOST      (MA_HA_ESP_ERR_ESP_TLS_BASE + 0x04)
#define MA_HA_ESP_ERR_TLS_SOCKET_SETOPT_FAILED        (MA_HA_ESP_ERR_ESP_TLS_BASE + 0x05)
#define MA_HA_ESP_ERR_TLS_CONNECTION_TIMEOUT          (MA_HA_ESP_ERR_ESP_TLS_BASE + 0x06)
#define MA_HA_ESP_ERR_TLS_TCP_CLOSED_FIN              (MA_HA_ESP_ERR_ESP_TLS_BASE + 0x08)
#define MA_HA_ESP_ERR_TLS_SERVER_HANDSHAKE_TIMEOUT    (MA_HA_ESP_ERR_ESP_TLS_BASE + 0x09)
#define MA_HA_ESP_ERR_MBEDTLS_FIRST                   (MA_HA_ESP_ERR_ESP_TLS_BASE + 0x10)  /* CERT_PARTLY_OK */
#define MA_HA_ESP_ERR_MBEDTLS_LAST                    (MA_HA_ESP_ERR_ESP_TLS_BASE + 0x1D)  /* SSL_READ_FAILED */
/* components/esp_common/include/esp_err.h */
#define MA_HA_ESP_ERR_NO_MEM                          0x101
/* mbedtls/x509.h, ssl.h, pk.h, bignum.h */
#define MA_HA_MBEDTLS_ERR_X509_CERT_VERIFY_FAILED     (-0x2700)
#define MA_HA_MBEDTLS_X509_BADCERT_NOT_TRUSTED        0x08
/* The pinned IDF carries mbedTLS 4 (TF-PSA-Crypto): every allocation failure, whether the SSL, X.509,
 * PK or bignum layer reports it, is the one PSA status below. The mbedTLS 3 values (-0x7F00 and
 * three more) are not what the pinned tree returns (plan 02-12 found this with _Static_assert). */
#define MA_HA_PSA_ERROR_INSUFFICIENT_MEMORY           (-141)

typedef enum {
    MA_HA_CAUSE_OK = 0,
    MA_HA_CAUSE_URL_INVALID,
    MA_HA_CAUSE_NO_TOKEN,
    MA_HA_CAUSE_DNS,
    MA_HA_CAUSE_TCP,            /* refused, timed out, unreachable */
    MA_HA_CAUSE_TLS_UNTRUSTED,  /* certificate not signed by a trusted CA */
    MA_HA_CAUSE_TLS_NO_MEM,     /* the TLS stack could not allocate */
    MA_HA_CAUSE_TLS_FAILED,     /* any other handshake failure, including a TLS 1.3-only server */
    MA_HA_CAUSE_REDIRECT,
    MA_HA_CAUSE_NOT_HA,
    MA_HA_CAUSE_AUTH_INVALID,
    MA_HA_CAUSE_NO_PIPELINE,
    MA_HA_CAUSE_TIMEOUT,
    MA_HA_CAUSE_BUSY,
    MA_HA_CAUSE_COUNT
} ma_ha_cause_t;

/* Where the Test-connection run stopped. */
typedef enum {
    MA_HA_STAGE_DONE = 0,       /* reached the end: cause OK */
    MA_HA_STAGE_URL,            /* the URL failed ma_ha_url_validate */
    MA_HA_STAGE_TOKEN,          /* no token configured or pasted */
    MA_HA_STAGE_CONNECT,        /* the TCP or TLS connection failed */
    MA_HA_STAGE_HTTP,           /* an HTTP answer (REST pre-flight or the WebSocket upgrade) */
    MA_HA_STAGE_AUTH,           /* the WebSocket auth exchange */
    MA_HA_STAGE_NO_PIPELINE,    /* connected and authenticated, pipeline/list was empty */
    MA_HA_STAGE_TIMEOUT,        /* nothing answered in time */
    MA_HA_STAGE_BUSY            /* the device could not take the single connection slot */
} ma_ha_stage_t;

#define MA_HA_AUTH_NONE     0   /* no auth_ok / auth_invalid arrived */
#define MA_HA_AUTH_OK       1
#define MA_HA_AUTH_INVALID  2

typedef struct {
    int32_t stage;          /* ma_ha_stage_t */
    int32_t tls_err;        /* esp_tls_last_esp_err */
    int32_t tls_stack_err;  /* esp_tls_stack_err (mbedTLS code) */
    uint32_t cert_flags;    /* esp_tls_cert_verify_flags */
    int32_t http_status;    /* HTTP status or WebSocket handshake status; 0 when none */
    int32_t sock_errno;     /* esp_transport_sock_errno */
    int32_t auth_result;    /* MA_HA_AUTH_* */
    int32_t ha_api_root;    /* a 2xx answer carried the Home Assistant API root body (nonzero) */
} ma_ha_cause_in_t;

ma_ha_cause_t ma_ha_cause_from(const ma_ha_cause_in_t *in);
/* The lowercase snake name used on the wire by /api/ha/test: "ok", "url_invalid", "no_token",
 * "dns", "tcp", "tls_untrusted", "tls_no_mem", "tls_failed", "redirect", "not_ha",
 * "auth_invalid", "no_pipeline", "timeout", "busy". "unknown" for a value out of range. */
const char *ma_ha_cause_name(ma_ha_cause_t cause);

/* ---- reconnect backoff (HA-01) ---------------------------------------------------------- */

/* Delay before reconnect attempt `attempt` (0 for the first): 1, 2, 4, 8, 16 s, then 30 s, with
 * +/-20% jitter taken from rand32 (rand32 % 401 == 200 is no jitter). Never below 800 ms. */
uint32_t ma_backoff_next_ms(uint32_t attempt, uint32_t rand32);

#ifdef __cplusplus
}
#endif
