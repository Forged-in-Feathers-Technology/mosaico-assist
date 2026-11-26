// SPDX-License-Identifier: Apache-2.0
// Pure C, no ESP-IDF header: see spike_prov.h. Tested on the host by
// spikes/_template/host/test_spike_prov_host.py.
#include "spike_prov.h"

#include <stddef.h>
#include <string.h>

void spike_zero(void *p, size_t n)
{
    volatile unsigned char *v = (volatile unsigned char *)p;
    while (n-- > 0) {
        *v++ = 0;
    }
}

bool spike_ct_equal(const void *a, const void *b, size_t n)
{
    const volatile unsigned char *x = (const volatile unsigned char *)a;
    const volatile unsigned char *y = (const volatile unsigned char *)b;
    unsigned char diff = 0;
    for (size_t i = 0; i < n; ++i) {
        diff |= (unsigned char)(x[i] ^ y[i]);
    }
    return diff == 0;
}

bool spike_nonce_from_random(uint32_t r, char out[SPIKE_NONCE_LEN + 1])
{
    /* 4,294,000,000 is the largest multiple of 1,000,000 that fits in 32 bits. */
    if (r >= 4294000000u) {
        return false;
    }
    uint32_t v = r % 1000000u;
    for (int i = SPIKE_NONCE_LEN - 1; i >= 0; --i) {
        out[i] = (char)('0' + (v % 10u));
        v /= 10u;
    }
    out[SPIKE_NONCE_LEN] = '\0';
    return true;
}

spike_line_status_t spike_line_feed(spike_line_t *line, const char *data, size_t n,
                                    size_t *consumed)
{
    size_t used = 0;
    while (used < n) {
        const char c = data[used++];
        if (c == '\n') {
            if (line->len > 0 && line->buf[line->len - 1] == '\r') {
                line->len--;
            }
            *consumed = used;
            return SPIKE_LINE_DONE;
        }
        if (line->len >= line->cap) {
            *consumed = used;
            return SPIKE_LINE_TOO_LONG;
        }
        line->buf[line->len++] = c;
    }
    *consumed = used;
    return SPIKE_LINE_MORE;
}

/* ---------------------------------------------------------------- JSON subset parser */

typedef struct {
    const char *p;
    const char *end;
} cursor_t;

typedef enum { F_STR, F_BOOL } kind_t;

typedef struct {
    const char *key;
    kind_t kind;
    size_t offset;
    size_t cap;
} field_t;

#define STR_FIELD(name, member, size) {name, F_STR, offsetof(spike_config_t, member), size}

static const field_t k_fields[] = {
    STR_FIELD("url_http", url_http, SPIKE_URL_MAX),
    STR_FIELD("url_https", url_https, SPIKE_URL_MAX),
    STR_FIELD("token", token, SPIKE_TOKEN_MAX),
    STR_FIELD("ca_pem", ca_pem, SPIKE_CA_MAX),
    STR_FIELD("helper_name", helper_name, SPIKE_NAME_MAX),
    {"allow_call", F_BOOL, offsetof(spike_config_t, allow_call), 0},
};
#define N_FIELDS (sizeof(k_fields) / sizeof(k_fields[0]))
#define SEEN_NONCE (1u << N_FIELDS)

static void skip_ws(cursor_t *c)
{
    while (c->p < c->end && (*c->p == ' ' || *c->p == '\t' || *c->p == '\r' || *c->p == '\n')) {
        c->p++;
    }
}

static int hex_digit(char ch)
{
    if (ch >= '0' && ch <= '9') {
        return ch - '0';
    }
    if (ch >= 'a' && ch <= 'f') {
        return ch - 'a' + 10;
    }
    if (ch >= 'A' && ch <= 'F') {
        return ch - 'A' + 10;
    }
    return -1;
}

static bool read_u4(cursor_t *c, uint32_t *out)
{
    if (c->end - c->p < 4) {
        return false;
    }
    uint32_t v = 0;
    for (int i = 0; i < 4; ++i) {
        const int d = hex_digit(c->p[i]);
        if (d < 0) {
            return false;
        }
        v = (v << 4) | (uint32_t)d;
    }
    c->p += 4;
    *out = v;
    return true;
}

/* Append one byte, keeping one byte for the NUL. */
static bool put(char *dst, size_t cap, size_t *n, unsigned char b)
{
    if (*n + 1 >= cap) {
        return false;
    }
    dst[(*n)++] = (char)b;
    return true;
}

static bool put_utf8(char *dst, size_t cap, size_t *n, uint32_t cp)
{
    if (cp < 0x80) {
        return put(dst, cap, n, (unsigned char)cp);
    }
    if (cp < 0x800) {
        return put(dst, cap, n, (unsigned char)(0xC0 | (cp >> 6))) &&
               put(dst, cap, n, (unsigned char)(0x80 | (cp & 0x3F)));
    }
    if (cp < 0x10000) {
        return put(dst, cap, n, (unsigned char)(0xE0 | (cp >> 12))) &&
               put(dst, cap, n, (unsigned char)(0x80 | ((cp >> 6) & 0x3F))) &&
               put(dst, cap, n, (unsigned char)(0x80 | (cp & 0x3F)));
    }
    return put(dst, cap, n, (unsigned char)(0xF0 | (cp >> 18))) &&
           put(dst, cap, n, (unsigned char)(0x80 | ((cp >> 12) & 0x3F))) &&
           put(dst, cap, n, (unsigned char)(0x80 | ((cp >> 6) & 0x3F))) &&
           put(dst, cap, n, (unsigned char)(0x80 | (cp & 0x3F)));
}

/* c->p is at the opening quote. Writes dst[0..n] with a NUL; dst has `cap` bytes. */
static spike_prov_status_t parse_string(cursor_t *c, char *dst, size_t cap)
{
    size_t n = 0;
    if (c->p >= c->end || *c->p != '"') {
        return SPIKE_PROV_E_SYNTAX;
    }
    c->p++;
    for (;;) {
        if (c->p >= c->end) {
            return SPIKE_PROV_E_SYNTAX;
        }
        const unsigned char ch = (unsigned char)*c->p++;
        if (ch == '"') {
            dst[n] = '\0';
            return SPIKE_PROV_OK;
        }
        if (ch < 0x20) {
            return SPIKE_PROV_E_SYNTAX; /* raw control byte, NUL included */
        }
        if (ch != '\\') {
            if (!put(dst, cap, &n, ch)) {
                return SPIKE_PROV_E_TOO_LONG;
            }
            continue;
        }
        if (c->p >= c->end) {
            return SPIKE_PROV_E_SYNTAX;
        }
        const char esc = *c->p++;
        unsigned char simple = 0;
        switch (esc) {
        case '"': simple = '"'; break;
        case '\\': simple = '\\'; break;
        case '/': simple = '/'; break;
        case 'b': simple = '\b'; break;
        case 'f': simple = '\f'; break;
        case 'n': simple = '\n'; break;
        case 'r': simple = '\r'; break;
        case 't': simple = '\t'; break;
        case 'u': {
            uint32_t cp;
            if (!read_u4(c, &cp) || cp == 0) {
                return SPIKE_PROV_E_SYNTAX;
            }
            if (cp >= 0xDC00 && cp <= 0xDFFF) {
                return SPIKE_PROV_E_SYNTAX; /* a low surrogate on its own */
            }
            if (cp >= 0xD800 && cp <= 0xDBFF) {
                uint32_t low;
                if (c->end - c->p < 2 || c->p[0] != '\\' || c->p[1] != 'u') {
                    return SPIKE_PROV_E_SYNTAX;
                }
                c->p += 2;
                if (!read_u4(c, &low) || low < 0xDC00 || low > 0xDFFF) {
                    return SPIKE_PROV_E_SYNTAX;
                }
                cp = 0x10000 + ((cp - 0xD800) << 10) + (low - 0xDC00);
            }
            if (!put_utf8(dst, cap, &n, cp)) {
                return SPIKE_PROV_E_TOO_LONG;
            }
            continue;
        }
        default:
            return SPIKE_PROV_E_SYNTAX;
        }
        if (!put(dst, cap, &n, simple)) {
            return SPIKE_PROV_E_TOO_LONG;
        }
    }
}

static bool take_word(cursor_t *c, const char *word)
{
    const size_t n = strlen(word);
    if ((size_t)(c->end - c->p) < n || memcmp(c->p, word, n) != 0) {
        return false;
    }
    c->p += n;
    return true;
}

static spike_prov_status_t parse_object(cursor_t *c, char nonce[SPIKE_NONCE_LEN + 1],
                                        spike_config_t *out, unsigned *seen)
{
    char key[16];
    skip_ws(c);
    if (c->p >= c->end || *c->p != '{') {
        return SPIKE_PROV_E_SYNTAX;
    }
    c->p++;
    skip_ws(c);
    if (c->p < c->end && *c->p == '}') {
        c->p++;
        return SPIKE_PROV_OK; /* empty: the nonce check refuses it */
    }
    for (;;) {
        skip_ws(c);
        spike_prov_status_t st = parse_string(c, key, sizeof key);
        if (st == SPIKE_PROV_E_TOO_LONG) {
            return SPIKE_PROV_E_UNKNOWN_KEY; /* longer than any known key */
        }
        if (st != SPIKE_PROV_OK) {
            return st;
        }
        skip_ws(c);
        if (c->p >= c->end || *c->p != ':') {
            return SPIKE_PROV_E_SYNTAX;
        }
        c->p++;
        skip_ws(c);

        if (strcmp(key, "nonce") == 0) {
            if (*seen & SEEN_NONCE) {
                return SPIKE_PROV_E_DUPLICATE;
            }
            if (c->p >= c->end || *c->p != '"') {
                return SPIKE_PROV_E_TYPE;
            }
            st = parse_string(c, nonce, SPIKE_NONCE_LEN + 1);
            if (st == SPIKE_PROV_E_TOO_LONG) {
                return SPIKE_PROV_E_NONCE;
            }
            if (st != SPIKE_PROV_OK) {
                return st;
            }
            *seen |= SEEN_NONCE;
        } else {
            size_t i = 0;
            while (i < N_FIELDS && strcmp(key, k_fields[i].key) != 0) {
                ++i;
            }
            if (i == N_FIELDS) {
                return SPIKE_PROV_E_UNKNOWN_KEY;
            }
            if (*seen & (1u << i)) {
                return SPIKE_PROV_E_DUPLICATE;
            }
            if (k_fields[i].kind == F_STR) {
                if (c->p >= c->end || *c->p != '"') {
                    return SPIKE_PROV_E_TYPE;
                }
                st = parse_string(c, (char *)out + k_fields[i].offset, k_fields[i].cap);
                if (st != SPIKE_PROV_OK) {
                    return st;
                }
            } else if (take_word(c, "true")) {
                out->allow_call = true;
            } else if (take_word(c, "false")) {
                out->allow_call = false;
            } else {
                return (c->p < c->end && *c->p == '"') ? SPIKE_PROV_E_TYPE : SPIKE_PROV_E_SYNTAX;
            }
            *seen |= 1u << i;
        }

        skip_ws(c);
        if (c->p >= c->end) {
            return SPIKE_PROV_E_SYNTAX;
        }
        if (*c->p == ',') {
            c->p++;
            continue;
        }
        if (*c->p == '}') {
            c->p++;
            return SPIKE_PROV_OK;
        }
        return SPIKE_PROV_E_SYNTAX;
    }
}

spike_prov_status_t spike_prov_parse(const char *line, size_t len, const char *expected,
                                     spike_config_t *out)
{
    if (out == NULL) {
        return SPIKE_PROV_E_ARG;
    }
    spike_zero(out, sizeof *out);
    if (line == NULL || expected == NULL || len > SPIKE_PROV_LINE_MAX) {
        return SPIKE_PROV_E_ARG;
    }
    for (int i = 0; i < SPIKE_NONCE_LEN; ++i) {
        if (expected[i] < '0' || expected[i] > '9') {
            return SPIKE_PROV_E_ARG;
        }
    }
    if (expected[SPIKE_NONCE_LEN] != '\0') {
        return SPIKE_PROV_E_ARG;
    }

    char nonce[SPIKE_NONCE_LEN + 1];
    spike_zero(nonce, sizeof nonce);
    unsigned seen = 0;
    cursor_t c = {line, line + len};

    spike_prov_status_t st = parse_object(&c, nonce, out, &seen);
    if (st == SPIKE_PROV_OK) {
        skip_ws(&c);
        if (c.p != c.end) {
            st = SPIKE_PROV_E_SYNTAX; /* bytes after the object */
        }
    }
    if (st == SPIKE_PROV_OK) {
        /* nonce is zero-padded to its full width, so the compare always reads 6 bytes; a
         * short or absent nonce differs from the 6 digits at a NUL. */
        const bool present = (seen & SEEN_NONCE) != 0;
        const bool same = spike_ct_equal(nonce, expected, SPIKE_NONCE_LEN);
        if (!(present & same)) {
            st = SPIKE_PROV_E_NONCE;
        }
    }
    spike_zero(nonce, sizeof nonce);
    if (st != SPIKE_PROV_OK) {
        spike_zero(out, sizeof *out);
    }
    return st;
}
