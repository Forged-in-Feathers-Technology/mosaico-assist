// SPDX-License-Identifier: Apache-2.0
/* Spike S5, stage 2 (plan 01-14): the Wyoming wire format. See wyoming_proto.h. */
#include "wyoming_proto.h"

#include <stdio.h>
#include <string.h>

#define MAX_DEPTH 4
#define FIELD_STR_MAX 64 /* longest string value kept, with the NUL */

typedef enum { F_STRING, F_UINT } field_kind_t;

typedef struct {
    const char *key;
    field_kind_t kind;
    bool seen;
    bool is_null;   /* the value was the literal null (strings only) */
    bool usable;    /* a string that fits and holds no escape or control character */
    char str[FIELD_STR_MAX];
    uint32_t num;
    bool num_big;   /* an integer with more digits than any bound allows */
} field_t;

typedef struct {
    const char *s;
    size_t n;
    size_t i;
} cursor_t;

static void skip_ws(cursor_t *c)
{
    while (c->i < c->n && (c->s[c->i] == ' ' || c->s[c->i] == '\t' || c->s[c->i] == '\r')) {
        c->i++;
    }
}

/* A JSON string at the cursor: returns its raw byte range (between the quotes) and moves past it.
 * Escapes are skipped over but never decoded; `plain` tells whether none was present. */
static bool scan_string(cursor_t *c, size_t *start, size_t *len, bool *plain)
{
    if (c->i >= c->n || c->s[c->i] != '"') {
        return false;
    }
    c->i++;
    *start = c->i;
    *plain = true;
    while (c->i < c->n) {
        const unsigned char ch = (unsigned char)c->s[c->i];
        if (ch == '"') {
            *len = c->i - *start;
            c->i++;
            return true;
        }
        if (ch < 0x20) {
            return false; /* a raw control character is not valid inside a JSON string */
        }
        if (ch == '\\') {
            *plain = false;
            c->i++;
            if (c->i >= c->n) {
                return false;
            }
        }
        c->i++;
    }
    return false;
}

static bool skip_value(cursor_t *c, int depth);

static bool skip_container(cursor_t *c, int depth, char close)
{
    if (depth >= MAX_DEPTH) {
        return false;
    }
    c->i++; /* the opening bracket */
    skip_ws(c);
    if (c->i < c->n && c->s[c->i] == close) {
        c->i++;
        return true;
    }
    for (;;) {
        if (close == '}') {
            size_t a, b;
            bool plain;
            skip_ws(c);
            if (!scan_string(c, &a, &b, &plain)) {
                return false;
            }
            skip_ws(c);
            if (c->i >= c->n || c->s[c->i] != ':') {
                return false;
            }
            c->i++;
        }
        if (!skip_value(c, depth + 1)) {
            return false;
        }
        skip_ws(c);
        if (c->i >= c->n) {
            return false;
        }
        if (c->s[c->i] == ',') {
            c->i++;
            continue;
        }
        if (c->s[c->i] == close) {
            c->i++;
            return true;
        }
        return false;
    }
}

static bool skip_value(cursor_t *c, int depth)
{
    skip_ws(c);
    if (c->i >= c->n) {
        return false;
    }
    const char ch = c->s[c->i];
    if (ch == '"') {
        size_t a, b;
        bool plain;
        return scan_string(c, &a, &b, &plain);
    }
    if (ch == '{') {
        return skip_container(c, depth, '}');
    }
    if (ch == '[') {
        return skip_container(c, depth, ']');
    }
    /* number, true, false, null: a run of token characters */
    const size_t start = c->i;
    while (c->i < c->n) {
        const char t = c->s[c->i];
        if ((t >= '0' && t <= '9') || (t >= 'a' && t <= 'z') || t == '-' || t == '+' || t == '.' || t == 'E') {
            c->i++;
        } else {
            break;
        }
    }
    return c->i > start;
}

static bool read_uint(cursor_t *c, field_t *f)
{
    const size_t start = c->i;
    uint64_t v = 0;
    while (c->i < c->n && c->s[c->i] >= '0' && c->s[c->i] <= '9') {
        v = v * 10 + (uint64_t)(c->s[c->i] - '0');
        if (v > 0xFFFFFFFFull) {
            f->num_big = true;
            v = 0xFFFFFFFFull;
        }
        c->i++;
    }
    if (c->i == start) {
        return false;
    }
    if (c->i < c->n) { /* a fraction, an exponent or a sign right after the digits is not an integer */
        const char t = c->s[c->i];
        if (t == '.' || t == 'e' || t == 'E') {
            return false;
        }
    }
    if (c->i - start > 1 && c->s[start] == '0') {
        return false; /* no leading zeros */
    }
    f->num = (uint32_t)v;
    return true;
}

/* Walk one flat-or-nested object, filling the wanted top-level fields and skipping the rest.
 * Returns WYO_OK, or WYO_ERR_BAD for any malformed text, a repeated wanted key, a wanted key of the
 * wrong type, or anything after the closing brace but whitespace. */
static wyo_status_t scan_object(const char *s, size_t n, field_t *fields, size_t count)
{
    cursor_t c = {s, n, 0};
    skip_ws(&c);
    if (c.i >= n || s[c.i] != '{') {
        return WYO_ERR_BAD;
    }
    c.i++;
    skip_ws(&c);
    if (c.i < n && s[c.i] == '}') {
        c.i++;
    } else {
        for (;;) {
            size_t ks, kl;
            bool plain;
            skip_ws(&c);
            if (!scan_string(&c, &ks, &kl, &plain)) {
                return WYO_ERR_BAD;
            }
            skip_ws(&c);
            if (c.i >= n || s[c.i] != ':') {
                return WYO_ERR_BAD;
            }
            c.i++;
            skip_ws(&c);
            field_t *f = NULL;
            if (plain) {
                for (size_t k = 0; k < count; k++) {
                    if (strlen(fields[k].key) == kl && memcmp(fields[k].key, s + ks, kl) == 0) {
                        f = &fields[k];
                        break;
                    }
                }
            }
            if (f == NULL) {
                if (!skip_value(&c, 1)) {
                    return WYO_ERR_BAD;
                }
            } else {
                if (f->seen) {
                    return WYO_ERR_BAD;
                }
                f->seen = true;
                if (f->kind == F_UINT) {
                    if (!read_uint(&c, f)) {
                        return WYO_ERR_BAD;
                    }
                } else if (c.i < n && s[c.i] == '"') {
                    size_t vs, vl;
                    bool vplain;
                    if (!scan_string(&c, &vs, &vl, &vplain)) {
                        return WYO_ERR_BAD;
                    }
                    if (vplain && vl < FIELD_STR_MAX) {
                        memcpy(f->str, s + vs, vl);
                        f->str[vl] = '\0';
                        f->usable = true;
                    }
                } else {
                    const size_t before = c.i;
                    if (!skip_value(&c, 1)) {
                        return WYO_ERR_BAD;
                    }
                    f->is_null = (c.i - before == 4 && memcmp(s + before, "null", 4) == 0);
                }
            }
            skip_ws(&c);
            if (c.i >= n) {
                return WYO_ERR_BAD;
            }
            if (s[c.i] == ',') {
                c.i++;
                continue;
            }
            if (s[c.i] == '}') {
                c.i++;
                break;
            }
            return WYO_ERR_BAD;
        }
    }
    skip_ws(&c);
    return c.i == n ? WYO_OK : WYO_ERR_BAD;
}

/* ------------------------------------------------------------------------------------ header */

static bool type_shape_ok(const char *t)
{
    const size_t len = strlen(t);
    if (len == 0 || len >= WYO_TYPE_MAX || !(t[0] >= 'a' && t[0] <= 'z')) {
        return false;
    }
    for (size_t k = 0; k < len; k++) {
        if (!((t[k] >= 'a' && t[k] <= 'z') || (t[k] >= '0' && t[k] <= '9') || t[k] == '-')) {
            return false;
        }
    }
    return true;
}

wyo_status_t wyoming_handle_line(const char *line, size_t len, wyo_header_t *out)
{
    memset(out, 0, sizeof *out);
    strcpy(out->type, "unknown");
    if (line == NULL || len == 0) {
        return WYO_ERR_BAD;
    }
    if (len > WYO_MAX_HEADER) {
        return WYO_ERR_LENGTH;
    }
    if (memchr(line, '\0', len) != NULL) {
        return WYO_ERR_BAD;
    }
    field_t f[3];
    memset(f, 0, sizeof f);
    f[0].key = "type";
    f[0].kind = F_STRING;
    f[1].key = "data_length";
    f[1].kind = F_UINT;
    f[2].key = "payload_length";
    f[2].kind = F_UINT;
    if (scan_object(line, len, f, 3) != WYO_OK || !f[0].seen || !f[0].usable) {
        return WYO_ERR_BAD;
    }
    if (f[1].num_big || f[2].num_big || f[1].num > WYO_MAX_DATA || f[2].num > WYO_MAX_PAYLOAD) {
        return WYO_ERR_LENGTH;
    }
    out->data_length = f[1].num;
    out->payload_length = f[2].num;
    if (type_shape_ok(f[0].str)) {
        strcpy(out->type, f[0].str);
    }
    static const struct {
        const char *name;
        wyo_rx_t kind;
    } known[] = {
        {"describe", WYO_RX_DESCRIBE},         {"ping", WYO_RX_PING},
        {"run-satellite", WYO_RX_RUN_SATELLITE}, {"audio-start", WYO_RX_AUDIO_START},
        {"audio-chunk", WYO_RX_AUDIO_CHUNK},   {"audio-stop", WYO_RX_AUDIO_STOP},
    };
    out->kind = WYO_RX_OTHER;
    for (size_t k = 0; k < sizeof known / sizeof known[0]; k++) {
        if (strcmp(out->type, known[k].name) == 0) {
            out->kind = known[k].kind;
        }
    }
    return WYO_OK;
}

/* ------------------------------------------------------------------------------------ replies */

size_t wyoming_info_json(char *buf, size_t cap)
{
    /* The same shape wyoming 1.10.2 builds for Info(satellite=Satellite(...)); that version's
     * Satellite has no `model` field, so the description says what this is. */
    const int n = snprintf(
        buf, cap,
        "{\"asr\": [], \"tts\": [], \"handle\": [], \"intent\": [], \"wake\": [], \"mic\": [], \"snd\": [], "
        "\"satellite\": {\"name\": \"" WYO_NAME "\", \"attribution\": {\"name\": \"mosaico-assist\", "
        "\"url\": \"\"}, \"installed\": true, \"description\": \"mosaico-assist protocol spike: no audio "
        "is recorded, played or kept\", \"version\": \"0.0.1\", \"area\": null, \"has_vad\": false, "
        "\"active_wake_words\": [], \"max_active_wake_words\": 1, \"supports_trigger\": false}}");
    return (n > 0 && (size_t)n < cap) ? (size_t)n : 0;
}

/* The header line of a reply that carries `data_len` bytes of data (0: none). */
static int put_header(char *out, size_t cap, const char *type, size_t data_len)
{
    if (data_len > 0) {
        return snprintf(out, cap, "{\"type\": \"%s\", \"version\": \"" WYO_VERSION "\", \"data_length\": %zu}\n",
                        type, data_len);
    }
    return snprintf(out, cap, "{\"type\": \"%s\", \"version\": \"" WYO_VERSION "\"}\n", type);
}

/* The echo text of a ping when it is a short string with no escape and no control character. */
static bool ping_text(const char *data, size_t data_len, char *text, size_t cap)
{
    if (data == NULL || data_len == 0) {
        return false;
    }
    field_t f[1];
    memset(f, 0, sizeof f);
    f[0].key = "text";
    f[0].kind = F_STRING;
    if (scan_object(data, data_len, f, 1) != WYO_OK || !f[0].usable || strlen(f[0].str) >= cap) {
        return false;
    }
    strcpy(text, f[0].str);
    return true;
}

size_t wyoming_reply(const wyo_header_t *h, const char *data, size_t data_len, char *out, size_t cap)
{
    if (h == NULL || out == NULL) {
        return 0;
    }
    if (h->kind == WYO_RX_DESCRIBE) {
        char info[WYO_REPLY_MAX];
        const size_t info_len = wyoming_info_json(info, sizeof info);
        if (info_len == 0) {
            return 0;
        }
        const int head = put_header(out, cap, "info", info_len);
        if (head <= 0 || (size_t)head + info_len >= cap) {
            return 0;
        }
        memcpy(out + head, info, info_len);
        return (size_t)head + info_len;
    }
    if (h->kind == WYO_RX_PING) {
        char text[FIELD_STR_MAX];
        char body[FIELD_STR_MAX + 16];
        const int blen = ping_text(data, data_len, text, sizeof text)
                             ? snprintf(body, sizeof body, "{\"text\": \"%s\"}", text)
                             : snprintf(body, sizeof body, "{\"text\": null}");
        if (blen <= 0 || (size_t)blen >= sizeof body) {
            return 0;
        }
        const int head = put_header(out, cap, "pong", (size_t)blen);
        if (head <= 0 || (size_t)head + (size_t)blen >= cap) {
            return 0;
        }
        memcpy(out + head, body, (size_t)blen);
        return (size_t)head + (size_t)blen;
    }
    if (h->kind == WYO_RX_AUDIO_STOP) {
        const int head = put_header(out, cap, "played", 0);
        return (head > 0 && (size_t)head < cap) ? (size_t)head : 0;
    }
    return 0;
}
