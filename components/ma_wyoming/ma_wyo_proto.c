// SPDX-License-Identifier: Apache-2.0
/* Wyoming header line parser (plan 04-02), ported from spike 05 (wyoming_proto.c). Pure C, no IDF
 * header. See ma_wyo_proto.h for the contract. */
#include "ma_wyo_proto.h"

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
 * Returns MA_WYO_OK, or MA_WYO_BAD for any malformed text, a repeated wanted key, a wanted key of the
 * wrong type, or anything after the closing brace but whitespace. */
static ma_wyo_status_t scan_object(const char *s, size_t n, field_t *fields, size_t count)
{
    cursor_t c = {s, n, 0};
    skip_ws(&c);
    if (c.i >= n || s[c.i] != '{') {
        return MA_WYO_BAD;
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
                return MA_WYO_BAD;
            }
            skip_ws(&c);
            if (c.i >= n || s[c.i] != ':') {
                return MA_WYO_BAD;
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
                    return MA_WYO_BAD;
                }
            } else {
                if (f->seen) {
                    return MA_WYO_BAD;
                }
                f->seen = true;
                if (f->kind == F_UINT) {
                    if (!read_uint(&c, f)) {
                        return MA_WYO_BAD;
                    }
                } else if (c.i < n && s[c.i] == '"') {
                    size_t vs, vl;
                    bool vplain;
                    if (!scan_string(&c, &vs, &vl, &vplain)) {
                        return MA_WYO_BAD;
                    }
                    if (vplain && vl < FIELD_STR_MAX) {
                        memcpy(f->str, s + vs, vl);
                        f->str[vl] = '\0';
                        f->usable = true;
                    }
                } else {
                    const size_t before = c.i;
                    if (!skip_value(&c, 1)) {
                        return MA_WYO_BAD;
                    }
                    f->is_null = (c.i - before == 4 && memcmp(s + before, "null", 4) == 0);
                }
            }
            skip_ws(&c);
            if (c.i >= n) {
                return MA_WYO_BAD;
            }
            if (s[c.i] == ',') {
                c.i++;
                continue;
            }
            if (s[c.i] == '}') {
                c.i++;
                break;
            }
            return MA_WYO_BAD;
        }
    }
    skip_ws(&c);
    return c.i == n ? MA_WYO_OK : MA_WYO_BAD;
}

/* ------------------------------------------------------------------------------------ header */

static bool type_shape_ok(const char *t)
{
    const size_t len = strlen(t);
    if (len == 0 || len >= sizeof(((ma_wyo_header_t *)0)->type) || !(t[0] >= 'a' && t[0] <= 'z')) {
        return false;
    }
    for (size_t k = 0; k < len; k++) {
        if (!((t[k] >= 'a' && t[k] <= 'z') || (t[k] >= '0' && t[k] <= '9') || t[k] == '-')) {
            return false;
        }
    }
    return true;
}

ma_wyo_status_t ma_wyo_parse_header(const char *line, size_t len, ma_wyo_header_t *out)
{
    memset(out, 0, sizeof *out);
    strcpy(out->type, "unknown");
    if (line == NULL || len == 0) {
        return MA_WYO_BAD;
    }
    if (len > MA_WYO_MAX_HEADER) {
        return MA_WYO_LENGTH;
    }
    if (memchr(line, '\0', len) != NULL) {
        return MA_WYO_BAD;
    }
    field_t f[3];
    memset(f, 0, sizeof f);
    f[0].key = "type";
    f[0].kind = F_STRING;
    f[1].key = "data_length";
    f[1].kind = F_UINT;
    f[2].key = "payload_length";
    f[2].kind = F_UINT;
    if (scan_object(line, len, f, 3) != MA_WYO_OK || !f[0].seen || !f[0].usable) {
        return MA_WYO_BAD;
    }
    if (f[1].num_big || f[2].num_big || f[1].num > MA_WYO_MAX_DATA || f[2].num > MA_WYO_MAX_PAYLOAD) {
        return MA_WYO_LENGTH;
    }
    out->data_length = f[1].num;
    out->payload_length = f[2].num;
    if (type_shape_ok(f[0].str)) {
        strcpy(out->type, f[0].str);
    }
    return MA_WYO_OK;
}
