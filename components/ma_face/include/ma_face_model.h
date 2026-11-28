/*
 * ma_face_model: the face's decision logic, pure C, no IDF or LVGL header (it also compiles on
 * the host). State precedence (UI-01), the caption sanitiser (UI-02, T-02-10), the touch
 * recogniser (VOX-06, D-11) and the device error copy (UI-SPEC "Copywriting Contract").
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ---- state precedence (UI-SPEC "Face States") ---- */

typedef enum {
    MA_FACE_IDLE = 0,
    MA_FACE_LISTENING,
    MA_FACE_THINKING,
    MA_FACE_SPEAKING,
    MA_FACE_MUTED,
    MA_FACE_ERROR,
    MA_FACE_DISCONNECTED,
} ma_face_state_t;

typedef enum {
    MA_LINK_UNCONFIGURED = 0,  /* no HA URL or token saved */
    MA_LINK_WIFI_DOWN,
    MA_LINK_PROVISIONING,      /* provisioning AP active, no STA */
    MA_LINK_HA_DOWN,
    MA_LINK_AUTH_FAILED,       /* HA rejected the token */
    MA_LINK_UP,
} ma_link_t;

typedef enum {
    MA_FACE_TURN_IDLE = 0,
    MA_FACE_TURN_LISTENING,
    MA_FACE_TURN_THINKING,
    MA_FACE_TURN_SPEAKING,
} ma_face_turn_t;

/* Error ids. 1..6 are the values of ma_voice_error_t (ma_voice_core.h), 0 is "no error";
 * TOKEN_REJECTED continues the list and is raised by the link layer, not by a turn. */
typedef enum {
    MA_FACE_ERR_NONE = 0,
    MA_FACE_ERR_NOTHING_HEARD = 1,
    MA_FACE_ERR_HA_UNREACHABLE = 2,
    MA_FACE_ERR_TOO_LONG = 3,
    MA_FACE_ERR_PIPELINE_ERROR = 4,
    MA_FACE_ERR_REPLY_AUDIO_FAILED = 5,
    MA_FACE_ERR_BUSY = 6,
    MA_FACE_ERR_TOKEN_REJECTED = 7,
} ma_face_error_t;

typedef struct {
    ma_link_t link;
    ma_face_turn_t turn;
    bool muted;
    int error_id;             /* ma_face_error_t; 0 = none */
    uint32_t error_until_ms;  /* the error is shown while now_ms is before this (wrap safe) */
    uint32_t now_ms;
} ma_face_inputs_t;

/* disconnected > error (until its hold expires) > listening, thinking, speaking > muted > idle. */
ma_face_state_t ma_face_resolve(const ma_face_inputs_t *in);

/* ---- caption sanitiser ---- */

/* Strict UTF-8 in, bytes 0x20-0x7E only out, always NUL terminated, never more than cap bytes
 * written (cap 0 writes nothing). U+2026 -> "...", curly quotes -> ' and ", en and em dash -> -,
 * NBSP and C0 controls and DEL -> space, accented Latin letters (U+00C0..U+017F) -> the base
 * letter, everything else -> ? (one ? per code point; one ? per invalid sequence, which takes
 * its stray continuation bytes with it). Returns the number of bytes written before the NUL. */
size_t ma_face_sanitize(const char *utf8, char *out, size_t cap);

/* ---- face view (plan 02-09): what the turn engine tells the face ---- */

#define MA_FACE_TEXT_MAX 1024

typedef struct {
    ma_link_t link;            /* the Home Assistant side; Wi-Fi comes from the face's own listener */
    ma_face_turn_t turn;
    bool muted;
    int error_id;              /* ma_face_error_t; 0 = none */
    char request_text[MA_FACE_TEXT_MAX];
    char response_text[MA_FACE_TEXT_MAX];
    uint32_t turn_id;          /* grows by one per turn; a view with an older id is dropped */
    bool clear_caption;        /* one-shot: clear the caption (cancel) */
    bool blink_mic_icon;       /* one-shot: a rejected button press while muted */
} ma_face_view_t;

/* link HA_DOWN, idle, not muted, no error, empty texts, turn_id 0. */
void ma_face_view_init(ma_face_view_t *v);

/* Merge `incoming` into `latest` (the newest view accepted so far, applied or not). Drops it and
 * returns false when incoming->turn_id is older than latest->turn_id (wrap safe). Otherwise copies
 * it in, passing both texts through ma_face_sanitize, and returns true. The one-shot flags are
 * sticky until the face consumes them: clear_caption is set when the turn_id grew or when either
 * view carried it, blink_mic_icon when either carried it. */
bool ma_face_view_merge(ma_face_view_t *latest, const ma_face_view_t *incoming);

/* ---- touch recogniser (UI-SPEC "Interaction Contract") ---- */

#define MA_TOUCH_STRIP_TOP_Y 336      /* the revealed strip covers y >= this */
#define MA_TOUCH_TAP_MAX_TRAVEL 24    /* px, exclusive */
#define MA_TOUCH_TAP_MAX_MS 600       /* ms, exclusive */
#define MA_TOUCH_SWIPE_MIN_START_Y 200
#define MA_TOUCH_SWIPE_UP_MIN 72      /* px of upward travel */
#define MA_TOUCH_SWIPE_MAX_MS 600     /* ms, inclusive */
#define MA_TOUCH_STRIP_DOWN_MIN 48    /* px of downward travel inside the strip */

typedef enum {
    MA_TOUCH_NONE = 0,
    MA_TOUCH_TAP,              /* cancel a turn (a tap never starts one, D-02) */
    MA_TOUCH_SWIPE_UP,         /* reveal the strip */
    MA_TOUCH_STRIP_TOUCH,      /* a touch began inside the visible strip; the strip owns it */
    MA_TOUCH_STRIP_SWIPE_DOWN, /* hide the strip */
    MA_TOUCH_HIDE_STRIP,       /* a tap outside the visible strip: hide it, consumed, no cancel */
} ma_touch_evt_t;

typedef struct {
    bool down;
    bool started_in_strip;
    bool strip_was_visible;
    int16_t start_x, start_y;
    int16_t last_x, last_y;
    uint32_t start_ms;
} ma_touch_rec_t;

void ma_touch_rec_init(ma_touch_rec_t *rec);

/* Feed one sample. `pressed` true with the pointer position, or false when the pointer is up or
 * lost; the coordinates of a release are ignored and the last pressed position is used. A
 * STRIP_TOUCH is returned on the press sample; every other event is returned on the release. */
ma_touch_evt_t ma_touch_rec_feed(ma_touch_rec_t *rec, bool pressed, int16_t x, int16_t y,
                                 uint32_t now_ms, bool strip_visible);

/* The face's recogniser. display_service ends a swipe that starts in its bottom 80 px (y >= 400)
 * the moment it has risen 72 px: it zeroes the snapshot and requests an exit, so the observer sees
 * the pointer lost at the last sample BEFORE 72 px. For such a start (and only such a start, not
 * inside the strip) a pointer lost after at least MA_TOUCH_EDGE_LOST_MIN px of upward travel,
 * |dx| <= up / 2 and within MA_TOUCH_SWIPE_MAX_MS is a SWIPE_UP. Everything else is
 * ma_touch_rec_feed(). */
#define MA_TOUCH_EDGE_START_Y 400
#define MA_TOUCH_EDGE_LOST_MIN 48
ma_touch_evt_t ma_touch_rec_feed_face(ma_touch_rec_t *rec, bool pressed, int16_t x, int16_t y,
                                      uint32_t now_ms, bool strip_visible);

/* ---- link wording (UI-SPEC "Copywriting Contract", D-12, PR-02) ---- */

typedef struct {
    bool sta_connected;
    bool sta_configured;
    bool ap_active;
    bool ever_connected;  /* the station has been up at least once since boot */
} ma_face_net_t;

/* The Wi-Fi state outranks the Home Assistant state: a down station is WIFI_DOWN, or
 * PROVISIONING when no network is configured and the provisioning AP is active. With the station
 * up, the Home Assistant link value is used, except that WIFI_DOWN or PROVISIONING from the
 * sender (it has no Wi-Fi opinion of its own) become HA_DOWN. */
ma_link_t ma_face_effective_link(const ma_face_net_t *net, ma_link_t ha_link);

/* The state line of the disconnected face; NULL for UP and for PROVISIONING (see
 * ma_face_provision_lines). ASCII, at most 50 characters. */
const char *ma_face_link_copy(ma_link_t link, bool ever_connected);

/* PR-02: `Join Wi-Fi "{ssid}"` and `Then open http://{ip}/ to set up`, both sanitised to ASCII
 * and always NUL terminated within their buffers (a too long value is cut). */
void ma_face_provision_lines(const char *ap_ssid, const char *ap_ip, char *line1, size_t cap1,
                             char *line2, size_t cap2);

/* ---- device error copy ---- */

/* The UI-SPEC line for an error id, ASCII, at most 50 characters; NULL for NONE or an unknown id. */
const char *ma_face_error_copy(int error_id);

#ifdef __cplusplus
}
#endif
