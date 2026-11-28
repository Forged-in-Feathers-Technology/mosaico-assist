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
    switch (in->turn) {
    case MA_FACE_TURN_LISTENING:
        return MA_FACE_LISTENING;
    case MA_FACE_TURN_THINKING:
        return MA_FACE_THINKING;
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
    latest->turn_id = incoming->turn_id;
    latest->clear_caption = clear;
    latest->blink_mic_icon = blink;
    (void)ma_face_sanitize(incoming->request_text, latest->request_text, sizeof(latest->request_text));
    (void)ma_face_sanitize(incoming->response_text, latest->response_text,
                           sizeof(latest->response_text));
    return true;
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
