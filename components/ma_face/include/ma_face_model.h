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
    MA_FACE_THINKING_AGENT,  /* a fallback brain works (D-05): turn thinking plus handoff; appended so ids 0..6 keep their value */
    MA_FACE_RINGING,         /* a timer rings (D-07): the ring view; appended so ids 0..7 keep their value */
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

/* Error ids. 0 is "no error". 1..6 equal the first six values of ma_voice_error_t by history only:
 * a voice error becomes a face id through ma_voice_map_error (ma_voice_map.h), never by number.
 * TOKEN_REJECTED is raised by the link layer, not by a turn; 8..13 are the Phase 3 turn errors. */
typedef enum {
    MA_FACE_ERR_NONE = 0,
    MA_FACE_ERR_NOTHING_HEARD = 1,
    MA_FACE_ERR_HA_UNREACHABLE = 2,
    MA_FACE_ERR_TOO_LONG = 3,
    MA_FACE_ERR_PIPELINE_ERROR = 4,
    MA_FACE_ERR_REPLY_AUDIO_FAILED = 5,
    MA_FACE_ERR_BUSY = 6,
    MA_FACE_ERR_TOKEN_REJECTED = 7,
    MA_FACE_ERR_NO_BRAIN = 8,
    MA_FACE_ERR_AGENT_NO_KEY = 9,
    MA_FACE_ERR_AGENT_KEY_REJECTED = 10,
    MA_FACE_ERR_AGENT_UNREACHABLE = 11,
    MA_FACE_ERR_AGENT_TIMEOUT = 12,
    MA_FACE_ERR_HA_AI_FAILED = 13,
} ma_face_error_t;

typedef struct {
    ma_link_t link;
    ma_face_turn_t turn;
    bool muted;
    int error_id;             /* ma_face_error_t; 0 = none */
    uint32_t error_until_ms;  /* the error is shown while now_ms is before this (wrap safe) */
    uint32_t now_ms;
    bool handoff;             /* the turn went to a fallback brain: thinking becomes thinking-agent */
    bool ringing;             /* at least one timer rings (plan 04-12, D-07) */
} ma_face_inputs_t;

/* disconnected > error (until its hold expires) > ringing > listening, thinking (thinking-agent with
 * handoff), speaking > muted > idle. A prompt (announcement or question) is a layout of the turn
 * states, not a state of its own, so it ranks with them, below ringing. */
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
#define MA_FACE_TOOL_NAME_MAX 48
#define MA_FACE_TOOL_OUTCOME_MAX 24
#define MA_FACE_PROMPT_MAX 256

/* What an HA announcement or question shows (plan 04-09, HA-05, HA-06). NONE = a voice turn. */
typedef enum {
    MA_FACE_PROMPT_NONE = 0,
    MA_FACE_PROMPT_ANNOUNCE,
    MA_FACE_PROMPT_QUESTION,
} ma_face_prompt_t;

/* Who answered the turn (D-08). The router decides; the face only draws. */
typedef enum {
    MA_FACE_ANSWER_NONE = 0,
    MA_FACE_ANSWER_HA,
    MA_FACE_ANSWER_HA_AI,
    MA_FACE_ANSWER_AGENT,
} ma_face_answerer_t;

/* The badge text: "HA", "HA AI", "Agent"; NULL for NONE or an unknown value. */
const char *ma_face_badge_text(int answerer);

typedef enum {
    MA_FACE_TOOL_READ = 0,
    MA_FACE_TOOL_CONTROL,
    MA_FACE_TOOL_BLOCKED,
    MA_FACE_TOOL_FAILED,
} ma_face_tool_kind_t;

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
    int answerer;              /* ma_face_answerer_t; sticky within a turn */
    bool handoff;              /* the turn went to a fallback brain; sticky within a turn */
    uint8_t tool_count;        /* tool calls of the agent this turn; sticky (never falls) within a turn */
    int tool_a_kind;           /* ma_face_tool_kind_t: the first call; valid when tool_count > 0 */
    char tool_a_name[MA_FACE_TOOL_NAME_MAX];
    char tool_a_outcome[MA_FACE_TOOL_OUTCOME_MAX];
    int tool_b_kind;           /* the latest call; valid when tool_count > 1 */
    char tool_b_name[MA_FACE_TOOL_NAME_MAX];
    char tool_b_outcome[MA_FACE_TOOL_OUTCOME_MAX];
    int prompt_kind;           /* ma_face_prompt_t: an announcement or an HA question; sticky within a turn */
    char prompt_text[MA_FACE_PROMPT_MAX];
} ma_face_view_t;

/* link HA_DOWN, idle, not muted, no error, empty texts, turn_id 0. */
void ma_face_view_init(ma_face_view_t *v);

/* Merge `incoming` into `latest` (the newest view accepted so far, applied or not). Drops it and
 * returns false when incoming->turn_id is older than latest->turn_id (wrap safe). Otherwise copies
 * it in, passing both texts and the tool names and outcomes through ma_face_sanitize, and returns
 * true. The one-shot flags are sticky until the face consumes them: clear_caption is set when the
 * turn_id grew or when either view carried it, blink_mic_icon when either carried it. Within a
 * turn (same turn_id) answerer and handoff once set are kept against a later NONE or false, and a
 * view with a lower tool_count does not replace the tool records; a newer turn takes the incoming
 * values as they are. prompt_kind and prompt_text follow the same rule: within a turn a later NONE
 * keeps the prompt and a later non-NONE kind replaces it (the text is sanitised); a newer turn takes
 * the incoming values, so a prompt is cleared by the next turn. */
bool ma_face_view_merge(ma_face_view_t *latest, const ma_face_view_t *incoming);

/* ---- caption layouts and tool lines (03-UI-SPEC "Caption layout", "Tool-call lines") ---- */

#define MA_FACE_BADGE_H 24
#define MA_FACE_TOOL_H 22
#define MA_FACE_BOTTOM_Y 456  /* nothing of any layout ends below this */

/* UTF-8 of the LV_SYMBOL glyphs the tool lines use (checked in the Montserrat 20 cmap). They are
 * added after the text is sanitised, so they are the only non-ASCII bytes of a tool line. */
#define MA_FACE_GLYPH_EYE "\xEF\x81\xAE"    /* LV_SYMBOL_EYE_OPEN U+F06E */
#define MA_FACE_GLYPH_OK "\xEF\x80\x8C"     /* LV_SYMBOL_OK U+F00C */
#define MA_FACE_GLYPH_CLOSE "\xEF\x80\x8D"  /* LV_SYMBOL_CLOSE U+F00D */

typedef enum {
    MA_FACE_LAYOUT_P = 0,  /* Phase 2 error layout: request, state line, reply-audio-failed response */
    MA_FACE_LAYOUT_H,      /* Home Assistant or HA AI answer, and every turn before the router decides */
    MA_FACE_LAYOUT_A,      /* on-device agent: compact request, badge, up to two tool lines, response */
    MA_FACE_LAYOUT_N,      /* announcement or HA question: label row and text row, no badge, no tool lines */
} ma_face_layout_kind_t;

typedef struct {
    int16_t req_y, req_h;
    bool has_badge;
    int16_t badge_y;       /* badge row, MA_FACE_BADGE_H high; 0 when there is no badge */
    uint8_t tool_slots;    /* tool rows in use, 0..2 (always 0 in P and H) */
    int16_t tool_a_y, tool_b_y;  /* MA_FACE_TOOL_H high; 0 when the slot is not in use */
    int16_t resp_y, resp_h;
    int16_t line_y;        /* the error state line (layout P only, else 0) */
} ma_face_layout_t;

/* Fill `out` for a layout kind and the number of tool slots in use (0..2, larger values count as 2). */
void ma_face_layout(ma_face_layout_kind_t kind, unsigned tool_slots, ma_face_layout_t *out);

#define MA_FACE_LABEL_ANNOUNCE "Announcement"
#define MA_FACE_LABEL_QUESTION "Home Assistant asks"

typedef struct {
    ma_face_layout_kind_t kind;  /* MA_FACE_LAYOUT_N, or MA_FACE_LAYOUT_H once a question has its transcript */
    const char *label;           /* the label row text; NULL when kind is H */
    bool show_text;              /* the text row has text (prompt_text is not empty) */
} ma_face_prompt_layout_t;

/* Layout choice for an announcement or HA question. Returns false (out untouched) when the view's
 * prompt_kind is NONE or unknown: the Phase 3 layouts apply. Otherwise true: ANNOUNCE and QUESTION
 * select Layout N with their label; a QUESTION view that carries request_text (the transcript of the
 * answer) selects Layout H with label NULL. */
bool ma_face_prompt_layout(const ma_face_view_t *v, ma_face_prompt_layout_t *out);

/* Tool rows used by `total` calls: 0, 1, or 2 (three or more use slot A for "+N earlier"). */
unsigned ma_face_tool_slots(unsigned total);

/* One tool line: the kind's glyph, a space, then "{name}: {state}" (read), "{name} -> {outcome}"
 * (control), "{name} -> blocked" or "{name} -> failed". name and outcome are sanitised to ASCII
 * first and cut to 16 (13 plus "...") and 11 (8 plus "...") characters; an empty control outcome
 * reads "done", an empty read state "unknown". Always NUL terminated within cap; returns the length
 * (0 for cap 0 or a NULL out). An unknown kind is treated as failed. */
size_t ma_face_tool_line(int kind, const char *name, const char *outcome, char *out, size_t cap);

/* Slot A text for `total` >= 3 calls: "+{total-1} earlier". Writes "" and returns 0 below 3. */
size_t ma_face_tool_overflow(unsigned total, char *out, size_t cap);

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

/* ---- Homie, the on-device agent's face (plan 04-09, D-09, D-25) ---- */

/* Homie replaces the eyes while the on-device agent answers (answerer AGENT) in thinking, thinking-agent,
 * speaking and idle. The caller adds the idle rule (the caption of the turn is still held). Listening,
 * muted, disconnected and error never show Homie. NULL v is false. */
bool ma_face_homie_wanted(const ma_face_view_t *v, ma_face_state_t st);
/* The same rule from the answerer value alone (the renderer keeps no whole view). */
bool ma_face_homie_wanted_for(int answerer, ma_face_state_t st);

typedef struct {
    int16_t x, y, w, h;  /* relative to the Homie box */
    int16_t r;           /* corner radius */
} ma_face_hpart_t;

typedef struct {
    int16_t box_w, box_h;
    ma_face_hpart_t chimney, body, eye_l, eye_r, mouth;
    int16_t roof[3][2];  /* the three roof points, relative to the box */
    int16_t roof_w;      /* roof line width */
} ma_face_homie_geom_t;

typedef enum {
    MA_FACE_HOMIE_GEOM_FULL = 0,  /* the UI-SPEC Homie: box 160 x 144 */
    MA_FACE_HOMIE_GEOM_MARK,      /* the same six parts at 1/4 scale: the 40 x 36 mark (D-25) */
} ma_face_homie_size_t;

void ma_face_homie_geom(ma_face_homie_size_t size, ma_face_homie_geom_t *out);

#define MA_FACE_MARK_X 32  /* top-left of the Homie mark on an agent screen */
#define MA_FACE_MARK_Y 70

/* ---- timers, ring and camera dot text and position rules (plan 04-09, HA-04, PRES-03) ---- */

#define MA_FACE_RING_HINT "Tap or press to stop"

/* The boxes the strings must fit (UI-SPEC): chip max width 336 less 2 x 16 padding at 24 px; ring name
 * line 384 at 32 px; card name 200 at 24 px; Layout N label 384 at 20 px. */
#define MA_FACE_CHIP_TEXT_PX 304
#define MA_FACE_RING_LINE_PX 384
#define MA_FACE_CARD_NAME_PX 200
#define MA_FACE_LABEL_PX 384

/* Width of an ASCII string in px in Montserrat 20, 24 or 32 (anything else counts as 24), from the
 * LVGL 9.5.0 glyph advances, each rounded to whole pixels as LVGL does. Kerning is not counted.
 * Non-printable bytes count 0. */
unsigned ma_face_text_px(int font_px, const char *ascii);
#define MA_FACE_TIMER_NAME_MAX 48

typedef struct {
    char name[MA_FACE_TIMER_NAME_MAX];  /* "" = unnamed */
    uint32_t remaining_s;
    bool due;                           /* reached zero and waiting to ring: shown as 0:00 */
} ma_face_timer_t;

typedef struct {
    uint8_t n;                          /* tracked timers shown, 0..3, soonest first */
    ma_face_timer_t e[3];
    uint8_t ringing;                    /* timers ringing now */
    bool ring_generic;                  /* the ringing timer is not tracked: "Timer done" */
    char ring_name[MA_FACE_TIMER_NAME_MAX];
} ma_face_timers_t;

/* "m:ss", or "h:mm:ss" from one hour. Always NUL terminated; returns the length. */
size_t ma_face_fmt_clock(uint32_t seconds, char *out, size_t cap);
/* The chip: "{name} {m:ss}" with " +{N}" for N further tracked timers; "Timer {m:ss}" unnamed; the
 * name is sanitised and cut to 12 characters (9 plus "..."), and cut further when the whole text would
 * be wider than MA_FACE_CHIP_TEXT_PX (a name of wide letters), so the countdown is never the part that
 * is cut off. "" when no timer is tracked. */
size_t ma_face_chip_text(const ma_face_timers_t *t, char *out, size_t cap);
/* A card row name: sanitised, cut to 14 (11 plus "...") and to MA_FACE_CARD_NAME_PX; empty gives
 * "Timer {slot}". */
size_t ma_face_card_name(const char *name, unsigned slot_1_based, char *out, size_t cap);
/* The ring view: name_line "{name} is done" (name cut to 12 and to MA_FACE_RING_LINE_PX) or "Timer done"; more_line "+{N} more done"
 * for N other ringing timers, else "". The hint line is MA_FACE_RING_HINT. */
void ma_face_ring_lines(const ma_face_timers_t *t, char *name_line, size_t c1, char *more_line,
                        size_t c3);
/* The camera dot is visible exactly when the stream is open. */
bool ma_face_dot_visible(bool stream_open);
/* Dot centre y after `lit_minutes` lit: 240, 248, 232, 240, repeating every 10 minutes. */
int32_t ma_face_dot_y(uint32_t lit_minutes);

/* ---- camera consent prompt (plan 05-08, D-13, D-14; 05-UI-SPEC addendum) ---- */

#define MA_FACE_CONSENT_PANEL_X 48
#define MA_FACE_CONSENT_PANEL_Y 112
#define MA_FACE_CONSENT_PANEL_W 384
#define MA_FACE_CONSENT_PANEL_H 288
#define MA_FACE_CONSENT_BTN_Y 304
#define MA_FACE_CONSENT_BTN_W 160
#define MA_FACE_CONSENT_BTN_H 72
#define MA_FACE_CONSENT_DENY_X 64
#define MA_FACE_CONSENT_ALLOW_X 256

typedef enum {
    MA_FACE_CONSENT_HIT_NONE = 0,
    MA_FACE_CONSENT_HIT_ALLOW,
    MA_FACE_CONSENT_HIT_DENY,
} ma_face_consent_hit_t;

/* Which prompt button a touch at (x, y) lands on. The button rectangles are half open (Deny x 64..223,
 * Allow x 256..415, both y 304..375); every other point, the gap between them included, is NONE. Nothing
 * but a button hit may ever count as an answer. */
ma_face_consent_hit_t ma_face_consent_hit(int32_t x, int32_t y);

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
