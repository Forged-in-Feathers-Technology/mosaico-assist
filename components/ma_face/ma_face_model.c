#include "ma_face_model.h"

#include <stdio.h>
#include <string.h>

/* ---- precedence ---- */

ma_face_state_t ma_face_resolve(const ma_face_inputs_t *in)
{
    if (in == NULL) {
        return MA_FACE_IDLE;
    }
    if (in->link != MA_LINK_UP) {
        return MA_FACE_DISCONNECTED;
    }
    if (in->error_id != MA_FACE_ERR_NONE && (int32_t)(in->error_until_ms - in->now_ms) > 0) {
        return MA_FACE_ERROR;
    }
    if (in->ringing) {
        return MA_FACE_RINGING;
    }
    switch (in->turn) {
    case MA_FACE_TURN_LISTENING:
        return MA_FACE_LISTENING;
    case MA_FACE_TURN_THINKING:
        return in->handoff ? MA_FACE_THINKING_AGENT : MA_FACE_THINKING;
    case MA_FACE_TURN_SPEAKING:
        return MA_FACE_SPEAKING;
    case MA_FACE_TURN_IDLE:
    default:
        break;
    }
    return in->muted ? MA_FACE_MUTED : MA_FACE_IDLE;
}

/* ---- sanitiser ---- */

/* U+00C0..U+00FF, one base letter each; '?' where no single letter exists (AE, ss, Thorn, x, /). */
static const char k_latin1[] =
    "AAAAAA?CEEEEIIII" /* C0..CF */
    "DNOOOOO?OUUUUY??" /* D0..DF */
    "aaaaaa?ceeeeiiii" /* E0..EF */
    "dnooooo?ouuuuy?y"; /* F0..FF */

/* U+0100..U+017F (Latin Extended-A); '?' for the ligatures IJ and OE, kra, n-apostrophe, Eng. */
static const char k_latin_ext_a[] =
    "AaAaAaCcCcCcCcDd" /* 0100 */
    "DdEeEeEeEeEeGgGg" /* 0110 */
    "GgGgHhHhIiIiIiIi" /* 0120 */
    "Ii??JjKk?LlLlLlL" /* 0130 */
    "lLlNnNnNn???OoOo" /* 0140 */
    "Oo??RrRrRrSsSsSs" /* 0150 */
    "SsTtTtTtUuUuUuUu" /* 0160 */
    "UuUuWwYyYZzZzZzs"; /* 0170 */

/* Decode one code point. Returns the number of bytes consumed (>= 1) and sets *cp, or sets *cp to
 * UINT32_MAX for an invalid sequence, consuming the lead byte and any run of stray continuation
 * bytes that follows it. */
static size_t decode(const unsigned char *s, uint32_t *cp)
{
    unsigned char b = s[0];
    size_t need;
    uint32_t v;
    unsigned char lo = 0x80, hi = 0xBF; /* range of the second byte */

    if (b < 0x80) {
        *cp = b;
        return 1;
    }
    if (b >= 0xC2 && b <= 0xDF) {
        need = 1;
        v = b & 0x1F;
    } else if (b >= 0xE0 && b <= 0xEF) {
        need = 2;
        v = b & 0x0F;
        if (b == 0xE0) {
            lo = 0xA0; /* no overlong */
        } else if (b == 0xED) {
            hi = 0x9F; /* no surrogates */
        }
    } else if (b >= 0xF0 && b <= 0xF4) {
        need = 3;
        v = b & 0x07;
        if (b == 0xF0) {
            lo = 0x90; /* no overlong */
        } else if (b == 0xF4) {
            hi = 0x8F; /* nothing above U+10FFFF */
        }
    } else {
        need = 0; /* 0x80..0xC1 and 0xF5..0xFF can never start a sequence */
    }
    if (need > 0) {
        size_t i;
        for (i = 1; i <= need; i++) {
            unsigned char c = s[i]; /* NUL stops the loop below: it is not a continuation byte */
            unsigned char l = (i == 1) ? lo : 0x80;
            unsigned char h = (i == 1) ? hi : 0xBF;
            if (c < l || c > h) {
                break;
            }
            v = (v << 6) | (c & 0x3F);
        }
        if (i > need) {
            *cp = v;
            return need + 1;
        }
    }
    /* invalid: take the lead byte and any stray continuation bytes after it */
    size_t n = 1;
    while ((s[n] & 0xC0) == 0x80) {
        n++;
    }
    *cp = UINT32_MAX;
    return n;
}

static const char *map_cp(uint32_t cp, char *single)
{
    if (cp == UINT32_MAX) {
        return "?";
    }
    if (cp < 0x80) {
        *single = (cp < 0x20 || cp == 0x7F) ? ' ' : (char)cp;
        single[1] = '\0';
        return single;
    }
    switch (cp) {
    case 0x00A0:
        return " ";
    case 0x2018:
    case 0x2019:
        return "'";
    case 0x201C:
    case 0x201D:
        return "\"";
    case 0x2013:
    case 0x2014:
        return "-";
    case 0x2026:
        return "...";
    default:
        break;
    }
    if (cp >= 0x00C0 && cp <= 0x00FF) {
        single[0] = k_latin1[cp - 0x00C0];
        single[1] = '\0';
        return single;
    }
    if (cp >= 0x0100 && cp <= 0x017F) {
        single[0] = k_latin_ext_a[cp - 0x0100];
        single[1] = '\0';
        return single;
    }
    return "?";
}

size_t ma_face_sanitize(const char *utf8, char *out, size_t cap)
{
    if (out == NULL || cap == 0) {
        return 0;
    }
    size_t w = 0;
    if (utf8 != NULL) {
        const unsigned char *s = (const unsigned char *)utf8;
        while (*s != 0) {
            uint32_t cp;
            char single[2];
            size_t used = decode(s, &cp);
            const char *rep = map_cp(cp, single);
            size_t len = strlen(rep);
            if (w + len > cap - 1) {
                break;
            }
            memcpy(out + w, rep, len);
            w += len;
            s += used;
        }
    }
    out[w] = '\0';
    return w;
}

/* ---- face view ---- */

void ma_face_view_init(ma_face_view_t *v)
{
    if (v == NULL) {
        return;
    }
    memset(v, 0, sizeof(*v));
    v->link = MA_LINK_HA_DOWN;
}

static void copy_tool(int *kind, char *name, size_t name_cap, char *outcome, size_t outcome_cap,
                      int in_kind, const char *in_name, const char *in_outcome)
{
    *kind = in_kind;
    (void)ma_face_sanitize(in_name, name, name_cap);
    (void)ma_face_sanitize(in_outcome, outcome, outcome_cap);
}

bool ma_face_view_merge(ma_face_view_t *latest, const ma_face_view_t *incoming)
{
    if (latest == NULL || incoming == NULL || latest == incoming) {
        return false;
    }
    int32_t step = (int32_t)(incoming->turn_id - latest->turn_id);
    if (step < 0) {
        return false;
    }
    bool clear = latest->clear_caption || incoming->clear_caption || step > 0;
    bool blink = latest->blink_mic_icon || incoming->blink_mic_icon;
    latest->link = incoming->link;
    latest->turn = incoming->turn;
    latest->muted = incoming->muted;
    latest->error_id = incoming->error_id;
    if (step > 0) {
        latest->answerer = incoming->answerer;
        latest->handoff = incoming->handoff;
    } else {
        if (incoming->answerer != MA_FACE_ANSWER_NONE) {
            latest->answerer = incoming->answerer;
        }
        latest->handoff = latest->handoff || incoming->handoff;
    }
    if (step > 0 || incoming->tool_count >= latest->tool_count) {
        latest->tool_count = incoming->tool_count;
        copy_tool(&latest->tool_a_kind, latest->tool_a_name, sizeof(latest->tool_a_name),
                  latest->tool_a_outcome, sizeof(latest->tool_a_outcome), incoming->tool_a_kind,
                  incoming->tool_a_name, incoming->tool_a_outcome);
        copy_tool(&latest->tool_b_kind, latest->tool_b_name, sizeof(latest->tool_b_name),
                  latest->tool_b_outcome, sizeof(latest->tool_b_outcome), incoming->tool_b_kind,
                  incoming->tool_b_name, incoming->tool_b_outcome);
    }
    if (step > 0 || incoming->prompt_kind != MA_FACE_PROMPT_NONE) {
        latest->prompt_kind = incoming->prompt_kind;
        (void)ma_face_sanitize(incoming->prompt_text, latest->prompt_text,
                               sizeof(latest->prompt_text));
    }
    latest->turn_id = incoming->turn_id;
    latest->clear_caption = clear;
    latest->blink_mic_icon = blink;
    (void)ma_face_sanitize(incoming->request_text, latest->request_text, sizeof(latest->request_text));
    (void)ma_face_sanitize(incoming->response_text, latest->response_text,
                           sizeof(latest->response_text));
    return true;
}

/* ---- who answered, layouts, tool lines ---- */

const char *ma_face_badge_text(int answerer)
{
    switch (answerer) {
    case MA_FACE_ANSWER_HA:
        return "HA";
    case MA_FACE_ANSWER_HA_AI:
        return "HA AI";
    case MA_FACE_ANSWER_AGENT:
        return "Agent";
    case MA_FACE_ANSWER_NONE:
    default:
        return NULL;
    }
}

unsigned ma_face_tool_slots(unsigned total)
{
    return total > 2 ? 2 : total;
}

void ma_face_layout(ma_face_layout_kind_t kind, unsigned tool_slots, ma_face_layout_t *out)
{
    if (out == NULL) {
        return;
    }
    memset(out, 0, sizeof(*out));
    if (tool_slots > 2) {
        tool_slots = 2;
    }
    switch (kind) {
    case MA_FACE_LAYOUT_A:
        out->req_y = 296;
        out->req_h = 24;
        out->has_badge = true;
        out->badge_y = 324;
        out->tool_slots = (uint8_t)tool_slots;
        out->tool_a_y = tool_slots >= 1 ? 352 : 0;
        out->tool_b_y = tool_slots >= 2 ? 374 : 0;
        if (tool_slots == 0) {
            out->resp_y = 352;
            out->resp_h = 84;
        } else if (tool_slots == 1) {
            out->resp_y = 380;
            out->resp_h = 56;
        } else {
            out->resp_y = 400;
            out->resp_h = 56;
        }
        break;
    case MA_FACE_LAYOUT_N:
        out->req_y = 296;  /* the label row */
        out->req_h = 24;
        out->resp_y = 328; /* the text row, ends y 412 */
        out->resp_h = 84;
        break;
    case MA_FACE_LAYOUT_H:
        out->req_y = 296;
        out->req_h = 44;
        out->has_badge = true;
        out->badge_y = 344;
        out->resp_y = 372;
        out->resp_h = 84;
        break;
    case MA_FACE_LAYOUT_P:
    default:
        out->req_y = 296;
        out->req_h = 44;
        out->resp_y = 408;  /* the reply-audio-failed response; the normal response is not shown */
        out->resp_h = 28;
        out->line_y = 348;
        break;
    }
}

bool ma_face_prompt_layout(const ma_face_view_t *v, ma_face_prompt_layout_t *out)
{
    if (v == NULL || out == NULL) {
        return false;
    }
    if (v->prompt_kind != MA_FACE_PROMPT_ANNOUNCE && v->prompt_kind != MA_FACE_PROMPT_QUESTION) {
        return false;
    }
    if (v->prompt_kind == MA_FACE_PROMPT_QUESTION && v->request_text[0] != '\0') {
        out->kind = MA_FACE_LAYOUT_H; /* the answer's transcript: a normal turn */
        out->label = NULL;
        out->show_text = false;
        return true;
    }
    out->kind = MA_FACE_LAYOUT_N;
    out->label = v->prompt_kind == MA_FACE_PROMPT_ANNOUNCE ? MA_FACE_LABEL_ANNOUNCE
                                                           : MA_FACE_LABEL_QUESTION;
    out->show_text = v->prompt_text[0] != '\0';
    return true;
}

/* Cut an already sanitised string to `max` characters: the first max - 3 plus "...". */
static void cut_to(char *s, size_t max)
{
    if (strlen(s) > max) {
        memcpy(s + max - 3, "...", 4);
    }
}

size_t ma_face_tool_line(int kind, const char *name, const char *outcome, char *out, size_t cap)
{
    if (out == NULL || cap == 0) {
        return 0;
    }
    char n[64];
    char o[32];
    (void)ma_face_sanitize(name != NULL ? name : "", n, sizeof(n));
    (void)ma_face_sanitize(outcome != NULL ? outcome : "", o, sizeof(o));
    cut_to(n, 16);
    cut_to(o, 11);
    int len;
    switch (kind) {
    case MA_FACE_TOOL_READ:
        len = snprintf(out, cap, MA_FACE_GLYPH_EYE " %s: %s", n, o[0] != '\0' ? o : "unknown");
        break;
    case MA_FACE_TOOL_CONTROL:
        len = snprintf(out, cap, MA_FACE_GLYPH_OK " %s -> %s", n, o[0] != '\0' ? o : "done");
        break;
    case MA_FACE_TOOL_BLOCKED:
        len = snprintf(out, cap, MA_FACE_GLYPH_CLOSE " %s -> blocked", n);
        break;
    case MA_FACE_TOOL_FAILED:
    default:
        len = snprintf(out, cap, MA_FACE_GLYPH_CLOSE " %s -> failed", n);
        break;
    }
    if (len < 0) {
        out[0] = '\0';
        return 0;
    }
    return (size_t)len < cap ? (size_t)len : cap - 1;
}

size_t ma_face_tool_overflow(unsigned total, char *out, size_t cap)
{
    if (out == NULL || cap == 0) {
        return 0;
    }
    if (total < 3) {
        out[0] = '\0';
        return 0;
    }
    int len = snprintf(out, cap, "+%u earlier", total - 1);
    if (len < 0) {
        out[0] = '\0';
        return 0;
    }
    return (size_t)len < cap ? (size_t)len : cap - 1;
}

/* ---- touch recogniser ---- */

void ma_touch_rec_init(ma_touch_rec_t *rec)
{
    if (rec != NULL) {
        memset(rec, 0, sizeof(*rec));
    }
}

static int32_t abs32(int32_t v)
{
    return v < 0 ? -v : v;
}

ma_touch_evt_t ma_touch_rec_feed(ma_touch_rec_t *rec, bool pressed, int16_t x, int16_t y,
                                 uint32_t now_ms, bool strip_visible)
{
    if (rec == NULL) {
        return MA_TOUCH_NONE;
    }
    if (pressed) {
        if (!rec->down) {
            rec->down = true;
            rec->start_x = x;
            rec->start_y = y;
            rec->start_ms = now_ms;
            rec->strip_was_visible = strip_visible;
            rec->started_in_strip = strip_visible && y >= MA_TOUCH_STRIP_TOP_Y;
            rec->last_x = x;
            rec->last_y = y;
            return rec->started_in_strip ? MA_TOUCH_STRIP_TOUCH : MA_TOUCH_NONE;
        }
        rec->last_x = x;
        rec->last_y = y;
        return MA_TOUCH_NONE;
    }
    if (!rec->down) {
        return MA_TOUCH_NONE;
    }
    rec->down = false;

    int32_t dx = (int32_t)rec->last_x - rec->start_x;
    int32_t dy = (int32_t)rec->last_y - rec->start_y;
    uint32_t dt = now_ms - rec->start_ms;

    if (rec->started_in_strip) {
        /* the strip owns this touch: it can hide the strip, never cancel a turn */
        return dy >= MA_TOUCH_STRIP_DOWN_MIN ? MA_TOUCH_STRIP_SWIPE_DOWN : MA_TOUCH_NONE;
    }
    if (dx * dx + dy * dy < MA_TOUCH_TAP_MAX_TRAVEL * MA_TOUCH_TAP_MAX_TRAVEL &&
        dt < MA_TOUCH_TAP_MAX_MS) {
        return rec->strip_was_visible ? MA_TOUCH_HIDE_STRIP : MA_TOUCH_TAP;
    }
    int32_t up = -dy;
    if (rec->start_y >= MA_TOUCH_SWIPE_MIN_START_Y && up >= MA_TOUCH_SWIPE_UP_MIN &&
        abs32(dx) <= up / 2 && dt <= MA_TOUCH_SWIPE_MAX_MS) {
        return MA_TOUCH_SWIPE_UP;
    }
    return MA_TOUCH_NONE;
}

ma_touch_evt_t ma_touch_rec_feed_face(ma_touch_rec_t *rec, bool pressed, int16_t x, int16_t y,
                                      uint32_t now_ms, bool strip_visible)
{
    if (rec == NULL) {
        return MA_TOUCH_NONE;
    }
    const bool was_down = rec->down;
    ma_touch_evt_t e = ma_touch_rec_feed(rec, pressed, x, y, now_ms, strip_visible);
    if (e == MA_TOUCH_NONE && !pressed && was_down && !rec->started_in_strip &&
        rec->start_y >= MA_TOUCH_EDGE_START_Y) {
        int32_t up = (int32_t)rec->start_y - rec->last_y;
        int32_t dx = (int32_t)rec->last_x - rec->start_x;
        if (up >= MA_TOUCH_EDGE_LOST_MIN && abs32(dx) <= up / 2 &&
            now_ms - rec->start_ms <= MA_TOUCH_SWIPE_MAX_MS) {
            return MA_TOUCH_SWIPE_UP;
        }
    }
    return e;
}

/* ---- error copy ---- */

const char *ma_face_error_copy(int error_id)
{
    switch (error_id) {
    case MA_FACE_ERR_NOTHING_HEARD:
        return "Didn't hear anything";
    case MA_FACE_ERR_HA_UNREACHABLE:
        return "Home Assistant not reachable. Check the network.";
    case MA_FACE_ERR_TOO_LONG:
        return "That took too long";
    case MA_FACE_ERR_PIPELINE_ERROR:
        return "Assist pipeline error. See Home Assistant logs.";
    case MA_FACE_ERR_REPLY_AUDIO_FAILED:
        return "Couldn't play the reply. Try asking again.";
    case MA_FACE_ERR_BUSY:
        return "Microphone busy. Try again.";
    case MA_FACE_ERR_TOKEN_REJECTED:
        return "Home Assistant token rejected";
    case MA_FACE_ERR_NO_BRAIN:
        return "No fallback brain set. Open the device web page.";
    case MA_FACE_ERR_AGENT_NO_KEY:
        return "Agent has no API key. Add one in the web page.";
    case MA_FACE_ERR_AGENT_KEY_REJECTED:
        return "Agent key rejected. Update it in the web page.";
    case MA_FACE_ERR_AGENT_UNREACHABLE:
        return "Agent not reachable. Check the network.";
    case MA_FACE_ERR_AGENT_TIMEOUT:
        return "The agent took too long. Try again.";
    case MA_FACE_ERR_HA_AI_FAILED:
        return "HA AI did not answer. See Home Assistant logs.";
    default:
        return NULL;
    }
}

/* ---- link wording ---- */

ma_link_t ma_face_effective_link(const ma_face_net_t *net, ma_link_t ha_link)
{
    if (net == NULL || !net->sta_connected) {
        if (net != NULL && !net->sta_configured && net->ap_active) {
            return MA_LINK_PROVISIONING;
        }
        return MA_LINK_WIFI_DOWN;
    }
    if (ha_link == MA_LINK_WIFI_DOWN || ha_link == MA_LINK_PROVISIONING) {
        return MA_LINK_HA_DOWN;
    }
    return ha_link;
}

const char *ma_face_link_copy(ma_link_t link, bool ever_connected)
{
    switch (link) {
    case MA_LINK_UNCONFIGURED:
        return "Set up Home Assistant in the device web page";
    case MA_LINK_WIFI_DOWN:
        return ever_connected ? "Reconnecting to Wi-Fi..." : "Connecting to Wi-Fi...";
    case MA_LINK_HA_DOWN:
        return "Reconnecting to Home Assistant...";
    case MA_LINK_AUTH_FAILED:
        return "Home Assistant token rejected";
    case MA_LINK_PROVISIONING:
    case MA_LINK_UP:
    default:
        return NULL;
    }
}

void ma_face_provision_lines(const char *ap_ssid, const char *ap_ip, char *line1, size_t cap1,
                             char *line2, size_t cap2)
{
    char ssid[68];
    char ip[40];
    (void)ma_face_sanitize(ap_ssid != NULL ? ap_ssid : "", ssid, sizeof(ssid));
    (void)ma_face_sanitize(ap_ip != NULL ? ap_ip : "", ip, sizeof(ip));
    if (line1 != NULL && cap1 > 0) {
        (void)snprintf(line1, cap1, "Join Wi-Fi \"%s\"", ssid);
    }
    if (line2 != NULL && cap2 > 0) {
        (void)snprintf(line2, cap2, "Then open http://%s/ to set up", ip);
    }
}

/* ---- Homie ---- */

bool ma_face_homie_wanted_for(int answerer, ma_face_state_t st)
{
    if (answerer != MA_FACE_ANSWER_AGENT) {
        return false;
    }
    return st == MA_FACE_THINKING || st == MA_FACE_THINKING_AGENT || st == MA_FACE_SPEAKING ||
           st == MA_FACE_IDLE;
}

bool ma_face_homie_wanted(const ma_face_view_t *v, ma_face_state_t st)
{
    return v != NULL && ma_face_homie_wanted_for(v->answerer, st);
}

/* One quarter, rounded to the nearest pixel (half up). */
static int16_t q4(int16_t v)
{
    return (int16_t)((v + 2) / 4);
}

static int16_t q4_min2(int16_t v)
{
    int16_t r = q4(v);
    return r < 2 ? 2 : r;
}

static ma_face_hpart_t part_mark(ma_face_hpart_t p)
{
    ma_face_hpart_t m = {q4(p.x), q4(p.y), q4_min2(p.w), q4_min2(p.h), q4(p.r)};
    return m;
}

void ma_face_homie_geom(ma_face_homie_size_t size, ma_face_homie_geom_t *out)
{
    if (out == NULL) {
        return;
    }
    /* the UI-SPEC Homie table; eye and mouth positions are the top-left of centres (64, 96) and (80, 124) */
    static const ma_face_homie_geom_t full = {
        .box_w = 160,
        .box_h = 144,
        .chimney = {112, 8, 20, 36, 4},
        .body = {24, 56, 112, 88, 20},
        .eye_l = {56, 80, 16, 32, 8},
        .eye_r = {88, 80, 16, 32, 8},
        .mouth = {68, 120, 24, 8, 4},
        .roof = {{8, 56}, {80, 8}, {152, 56}},
        .roof_w = 14,
    };
    if (size != MA_FACE_HOMIE_GEOM_MARK) {
        *out = full;
        return;
    }
    out->box_w = q4(full.box_w);
    out->box_h = q4(full.box_h);
    out->chimney = part_mark(full.chimney);
    out->body = part_mark(full.body);
    out->eye_l = part_mark(full.eye_l);
    out->eye_r = part_mark(full.eye_r);
    out->mouth = part_mark(full.mouth);
    for (int i = 0; i < 3; i++) {
        out->roof[i][0] = q4(full.roof[i][0]);
        out->roof[i][1] = q4(full.roof[i][1]);
    }
    out->roof_w = q4_min2(full.roof_w);
}

/* ---- timers, ring, dot ---- */

static void strlcpy_safe(char *dst, const char *src, size_t cap)
{
    if (cap == 0) {
        return;
    }
    size_t n = strlen(src);
    if (n > cap - 1) {
        n = cap - 1;
    }
    memcpy(dst, src, n);
    dst[n] = '\0';
}

/* ---- text width (Montserrat advances, LVGL 9.5.0) ---- */

/* Advance of every ASCII glyph 0x20..0x7E in 1/16 px, decoded from the LVGL font sources and kept in
 * tools/ci/ma_face_host/montserrat_advances.json, which the host test compares with these tables. */
static const uint16_t k_adv20[95] = {
    86, 86, 125, 225, 199, 270, 220, 67, 108, 108, 128, 186,
    73, 123, 73, 113, 213, 118, 184, 183, 214, 184, 197, 191,
    206, 197, 73, 73, 186, 186, 186, 183, 331, 234, 242, 231,
    264, 214, 203, 247, 260, 99, 164, 230, 190, 306, 260, 269,
    231, 269, 233, 199, 188, 253, 228, 360, 215, 207, 210, 107,
    113, 107, 187, 160, 192, 191, 218, 183, 218, 196, 113, 221,
    218, 89, 91, 197, 89, 338, 218, 203, 218, 218, 131, 160,
    132, 217, 179, 288, 177, 179, 167, 112, 96, 112, 186,
};
static const uint16_t k_adv24[95] = {
    103, 103, 150, 270, 238, 324, 263, 81, 129, 130, 154, 223,
    87, 147, 87, 135, 256, 142, 220, 220, 257, 220, 237, 230,
    247, 237, 87, 87, 223, 223, 223, 220, 397, 281, 291, 278,
    317, 257, 244, 296, 312, 119, 197, 276, 228, 367, 312, 323,
    277, 323, 279, 238, 225, 304, 273, 432, 258, 248, 252, 128,
    135, 128, 224, 192, 230, 230, 262, 219, 262, 235, 136, 265,
    262, 107, 109, 237, 107, 406, 262, 244, 262, 262, 157, 192,
    159, 260, 215, 345, 212, 215, 200, 135, 115, 135, 223,
};
static const uint16_t k_adv32[95] = {
    138, 137, 200, 360, 318, 432, 351, 108, 173, 173, 205, 298,
    116, 196, 116, 180, 342, 189, 294, 293, 343, 294, 316, 306,
    330, 316, 116, 116, 298, 298, 298, 293, 529, 375, 388, 370,
    423, 343, 325, 395, 416, 159, 263, 368, 304, 489, 416, 430,
    370, 430, 372, 318, 301, 405, 365, 577, 345, 331, 336, 170,
    180, 170, 298, 256, 307, 306, 349, 292, 349, 313, 181, 353,
    349, 143, 145, 315, 143, 541, 349, 325, 349, 349, 210, 257,
    212, 347, 286, 460, 283, 286, 267, 180, 153, 180, 298,
};

unsigned ma_face_text_px(int font_px, const char *s)
{
    const uint16_t *adv = font_px == 20 ? k_adv20 : (font_px == 32 ? k_adv32 : k_adv24);
    unsigned w = 0;
    for (; s != NULL && *s != '\0'; s++) {
        unsigned char c = (unsigned char)*s;
        if (c >= 0x20 && c <= 0x7E) {
            w += (unsigned)((adv[c - 0x20] + 8) >> 4); /* LVGL rounds each advance to whole pixels */
        }
    }
    return w;
}

/* The name that fits: `sane` is sanitised; it is cut to `max` characters (max - 3 plus "..."), then
 * shortened further until name + `rest` fits `budget` px in `font_px`. Kerning is not counted. */
static void fit_name(const char *sane, size_t max, int font_px, unsigned budget, const char *rest,
                     char *out, size_t cap)
{
    char tmp[MA_FACE_TIMER_NAME_MAX + 8];
    const size_t len = strlen(sane);
    const unsigned rest_px = ma_face_text_px(font_px, rest);
    size_t k;

    if (len <= max) {
        strlcpy_safe(tmp, sane, sizeof(tmp));
        if (ma_face_text_px(font_px, tmp) + rest_px <= budget) {
            strlcpy_safe(out, tmp, cap);
            return;
        }
        k = len > 3 ? len - 1 : 0;
    } else {
        k = max - 3;
    }
    for (;; k--) {
        memcpy(tmp, sane, k);
        memcpy(tmp + k, "...", 4);
        if (ma_face_text_px(font_px, tmp) + rest_px <= budget || k == 0) {
            break;
        }
    }
    strlcpy_safe(out, tmp, cap);
}


size_t ma_face_fmt_clock(uint32_t seconds, char *out, size_t cap)
{
    if (out == NULL || cap == 0) {
        return 0;
    }
    int n;
    if (seconds >= 3600) {
        n = snprintf(out, cap, "%u:%02u:%02u", (unsigned)(seconds / 3600),
                     (unsigned)((seconds / 60) % 60), (unsigned)(seconds % 60));
    } else {
        n = snprintf(out, cap, "%u:%02u", (unsigned)(seconds / 60), (unsigned)(seconds % 60));
    }
    if (n < 0) {
        out[0] = '\0';
        return 0;
    }
    return (size_t)n < cap ? (size_t)n : cap - 1;
}

size_t ma_face_chip_text(const ma_face_timers_t *t, char *out, size_t cap)
{
    if (out == NULL || cap == 0) {
        return 0;
    }
    out[0] = '\0';
    if (t == NULL || t->n == 0) {
        return 0;
    }
    const unsigned n = t->n > 3 ? 3 : t->n;
    char sane[MA_FACE_TIMER_NAME_MAX + 8];
    char name[MA_FACE_TIMER_NAME_MAX + 8];
    char rest[32];
    char clock[16];
    (void)ma_face_sanitize(t->e[0].name, sane, sizeof(sane));
    (void)ma_face_fmt_clock(t->e[0].due ? 0 : t->e[0].remaining_s, clock, sizeof(clock));
    if (n > 1) {
        (void)snprintf(rest, sizeof(rest), " %s +%u", clock, n - 1);
    } else {
        (void)snprintf(rest, sizeof(rest), " %s", clock);
    }
    if (sane[0] == '\0') {
        strlcpy_safe(name, "Timer", sizeof(name));
    } else {
        fit_name(sane, 12, 24, MA_FACE_CHIP_TEXT_PX, rest, name, sizeof(name));
    }
    int len = snprintf(out, cap, "%s%s", name, rest);
    if (len < 0) {
        out[0] = '\0';
        return 0;
    }
    return (size_t)len < cap ? (size_t)len : cap - 1;
}

size_t ma_face_card_name(const char *name, unsigned slot_1_based, char *out, size_t cap)
{
    if (out == NULL || cap == 0) {
        return 0;
    }
    char sane[MA_FACE_TIMER_NAME_MAX + 8];
    char n[MA_FACE_TIMER_NAME_MAX + 8];
    (void)ma_face_sanitize(name != NULL ? name : "", sane, sizeof(sane));
    int len;
    if (sane[0] == '\0') {
        len = snprintf(out, cap, "Timer %u", slot_1_based);
    } else {
        fit_name(sane, 14, 24, MA_FACE_CARD_NAME_PX, "", n, sizeof(n));
        len = snprintf(out, cap, "%s", n);
    }
    if (len < 0) {
        out[0] = '\0';
        return 0;
    }
    return (size_t)len < cap ? (size_t)len : cap - 1;
}

void ma_face_ring_lines(const ma_face_timers_t *t, char *name_line, size_t c1, char *more_line,
                        size_t c3)
{
    if (name_line != NULL && c1 > 0) {
        name_line[0] = '\0';
    }
    if (more_line != NULL && c3 > 0) {
        more_line[0] = '\0';
    }
    if (t == NULL) {
        return;
    }
    if (name_line != NULL && c1 > 0) {
        char sane[MA_FACE_TIMER_NAME_MAX + 8];
        char n[MA_FACE_TIMER_NAME_MAX + 8];
        (void)ma_face_sanitize(t->ring_name, sane, sizeof(sane));
        if (t->ring_generic || sane[0] == '\0') {
            (void)snprintf(name_line, c1, "Timer done");
        } else {
            fit_name(sane, 12, 32, MA_FACE_RING_LINE_PX, " is done", n, sizeof(n));
            (void)snprintf(name_line, c1, "%s is done", n);
        }
    }
    if (more_line != NULL && c3 > 0 && t->ringing > 1) {
        (void)snprintf(more_line, c3, "+%u more done", (unsigned)t->ringing - 1);
    }
}

bool ma_face_dot_visible(bool stream_open)
{
    return stream_open;
}

int32_t ma_face_dot_y(uint32_t lit_minutes)
{
    static const int32_t k_y[4] = {240, 248, 232, 240};
    return k_y[(lit_minutes / 10) % 4];
}

/* ---- camera consent prompt (plan 05-08) ---- */

ma_face_consent_hit_t ma_face_consent_hit(int32_t x, int32_t y)
{
    if (y < MA_FACE_CONSENT_BTN_Y || y >= MA_FACE_CONSENT_BTN_Y + MA_FACE_CONSENT_BTN_H) {
        return MA_FACE_CONSENT_HIT_NONE;
    }
    if (x >= MA_FACE_CONSENT_DENY_X && x < MA_FACE_CONSENT_DENY_X + MA_FACE_CONSENT_BTN_W) {
        return MA_FACE_CONSENT_HIT_DENY;
    }
    if (x >= MA_FACE_CONSENT_ALLOW_X && x < MA_FACE_CONSENT_ALLOW_X + MA_FACE_CONSENT_BTN_W) {
        return MA_FACE_CONSENT_HIT_ALLOW;
    }
    return MA_FACE_CONSENT_HIT_NONE;
}
