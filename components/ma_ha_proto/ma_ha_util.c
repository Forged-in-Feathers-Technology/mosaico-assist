/*
 * ma_ha_proto: URL rules and the TTS fetch-target rebase. Pure C, no IDF header.
 * ma_tts_rebase ports spikes/03-ha-payloads/scripts/capture.py fetch_target.
 */
#include "ma_ha_proto.h"

#include <stdio.h>
#include <string.h>

#define SPEECH_URL_CHARS_MAX 2048

static char lower(char c)
{
    return (c >= 'A' && c <= 'Z') ? (char)(c - 'A' + 'a') : c;
}

static bool is_alpha(char c)
{
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z');
}

static bool is_alnum(char c)
{
    return is_alpha(c) || (c >= '0' && c <= '9');
}

/* Case-insensitive equality of a[0..an) with the lower-case literal b. */
static bool eq_nocase(const char *a, size_t an, const char *b)
{
    if (strlen(b) != an) {
        return false;
    }
    for (size_t i = 0; i < an; i++) {
        if (lower(a[i]) != b[i]) {
            return false;
        }
    }
    return true;
}

/* A port string: 1 to 5 ASCII digits, value 0..65535. */
static bool parse_port(const char *s, size_t n, long *out)
{
    if (n == 0 || n > 5) {
        return false;
    }
    long v = 0;
    for (size_t i = 0; i < n; i++) {
        if (s[i] < '0' || s[i] > '9') {
            return false;
        }
        v = v * 10 + (s[i] - '0');
    }
    if (v > 65535) {
        return false;
    }
    *out = v;
    return true;
}

typedef struct {
    const char *host;   /* without brackets */
    size_t host_len;
    bool bracketed;
    long port;          /* -1 when the authority names none */
    bool userinfo;      /* an '@' appeared */
} authority_t;

/* Split "[userinfo@]host[:port]" the way urlsplit does (userinfo up to the last '@, host up to the
 * first ':', or a bracketed IPv6 literal). False for a malformed port or an unclosed bracket. */
static bool split_authority(const char *a, size_t n, authority_t *out)
{
    memset(out, 0, sizeof *out);
    out->port = -1;
    const char *at = NULL;
    for (size_t i = 0; i < n; i++) {
        if (a[i] == '@') {
            at = a + i;
        }
    }
    const char *info = a;
    size_t info_len = n;
    if (at != NULL) {
        out->userinfo = true;
        info = at + 1;
        info_len = n - (size_t)(info - a);
    }
    const char *port = NULL;
    size_t port_len = 0;
    if (info_len > 0 && info[0] == '[') {
        const char *close = memchr(info, ']', info_len);
        if (close == NULL) {
            return false;
        }
        out->bracketed = true;
        out->host = info + 1;
        out->host_len = (size_t)(close - info) - 1;
        const char *rest = close + 1;
        const size_t rest_len = info_len - (size_t)(rest - info);
        if (rest_len > 0) {
            if (rest[0] != ':') {
                return false;
            }
            port = rest + 1;
            port_len = rest_len - 1;
        }
    } else {
        const char *colon = memchr(info, ':', info_len);
        out->host = info;
        out->host_len = colon ? (size_t)(colon - info) : info_len;
        if (colon != NULL) {
            port = colon + 1;
            port_len = info_len - (size_t)(port - info);
        }
    }
    if (port != NULL && port_len > 0 && !parse_port(port, port_len, &out->port)) {
        return false;
    }
    return true;
}

bool ma_ha_url_validate(const char *url, ma_ha_url_t *parts)
{
    if (url == NULL) {
        return false;
    }
    const size_t n = strlen(url);
    if (n == 0 || n > MA_HA_BASE_URL_MAX) {
        return false;
    }
    for (size_t i = 0; i < n; i++) {
        const unsigned char c = (unsigned char)url[i];
        if (c <= 0x20 || c >= 0x7F || c == '\\' || c == '?' || c == '#') {
            return false;
        }
    }
    bool tls;
    size_t head;
    if (n > 7 && eq_nocase(url, 7, "http://")) {
        tls = false;
        head = 7;
    } else if (n > 8 && eq_nocase(url, 8, "https://")) {
        tls = true;
        head = 8;
    } else {
        return false;
    }
    const char *auth = url + head;
    const char *slash = memchr(auth, '/', n - head);
    const size_t auth_len = slash ? (size_t)(slash - auth) : n - head;
    if (slash != NULL && slash[1] != '\0') {
        return false;   /* only "/" may follow the authority */
    }
    authority_t a;
    if (auth_len == 0 || !split_authority(auth, auth_len, &a) || a.userinfo || a.host_len == 0 ||
        (a.port == 0)) {
        return false;
    }
    if (auth[auth_len - 1] == ':') {
        return false;   /* "host:" with no port */
    }
    for (size_t i = 0; i < a.host_len; i++) {
        const char c = a.host[i];
        const bool ok = a.bracketed ? (is_alnum(c) || c == ':' || c == '.')
                                    : (is_alnum(c) || c == '.' || c == '-' || c == '_');
        if (!ok) {
            return false;
        }
    }
    if (parts != NULL) {
        memset(parts, 0, sizeof *parts);
        parts->tls = tls;
        parts->port = a.port > 0 ? (uint16_t)a.port : 0;
        const size_t extra = a.bracketed ? 2 : 0;
        parts->host[0] = a.bracketed ? '[' : '\0';
        memcpy(parts->host + (a.bracketed ? 1 : 0), a.host, a.host_len);
        if (a.bracketed) {
            parts->host[1 + a.host_len] = ']';
        }
        parts->host[a.host_len + extra] = '\0';
    }
    return true;
}

static bool put(char *out, size_t cap, size_t *pos, const char *s, size_t len)
{
    if (len >= cap - *pos) {   /* keep room for the NUL */
        return false;
    }
    memcpy(out + *pos, s, len);
    *pos += len;
    out[*pos] = '\0';
    return true;
}

bool ma_tts_rebase(const char *speech_url, const char *base_url, char *out, size_t cap, bool *rebased)
{
    if (rebased != NULL) {
        *rebased = false;
    }
    if (out == NULL || cap == 0) {
        return false;
    }
    out[0] = '\0';
    ma_ha_url_t home;
    if (speech_url == NULL || base_url == NULL || !ma_ha_url_validate(base_url, &home)) {
        return false;
    }
    const size_t n = strlen(speech_url);
    if (n == 0 || n > SPEECH_URL_CHARS_MAX) {
        return false;
    }
    for (size_t i = 0; i < n; i++) {
        const unsigned char c = (unsigned char)speech_url[i];
        if (c <= 0x20 || c == 0x7F) {
            return false;
        }
    }

    /* scheme: letters, digits, "+-." up to the first ':' (before any '/', '?' or '#') */
    const char *p = speech_url;
    bool speech_tls = false;
    if (is_alpha(p[0])) {
        size_t i = 1;
        while (i < n && (is_alnum(p[i]) || p[i] == '+' || p[i] == '-' || p[i] == '.')) {
            i++;
        }
        if (i < n && p[i] == ':') {
            if (eq_nocase(p, i, "https")) {
                speech_tls = true;
            } else if (!eq_nocase(p, i, "http")) {
                return false;   /* ftp, file, javascript, "ha.test" before a port ... */
            }
            p += i + 1;
        }
    }

    /* authority: only after "//" */
    const char *auth = NULL;
    size_t auth_len = 0;
    if (p[0] == '/' && p[1] == '/') {
        p += 2;
        auth = p;
        while (*p != '\0' && *p != '/' && *p != '?' && *p != '#') {
            p++;
        }
        auth_len = (size_t)(p - auth);
    }

    /* path and query; the fragment is dropped */
    const char *path = p;
    size_t path_len = 0;
    while (path[path_len] != '\0' && path[path_len] != '?' && path[path_len] != '#') {
        path_len++;
    }
    const char *query = NULL;
    size_t query_len = 0;
    if (path[path_len] == '?') {
        query = path + path_len + 1;
        while (query[query_len] != '\0' && query[query_len] != '#') {
            query_len++;
        }
    }
    if (path_len == 0 || path[0] != '/' || memchr(path, '\\', path_len) != NULL ||
        (query_len > 0 && memchr(query, '\\', query_len) != NULL)) {
        return false;
    }

    bool same = true;
    if (auth_len > 0) {
        authority_t a;
        if (!split_authority(auth, auth_len, &a)) {
            return false;
        }
        const size_t home_len = strlen(home.host);
        const char *home_host = home.host;
        size_t home_host_len = home_len;
        if (home_len >= 2 && home.host[0] == '[') {
            home_host++;
            home_host_len -= 2;
        }
        bool names = a.host_len == home_host_len;
        for (size_t i = 0; names && i < a.host_len; i++) {
            names = lower(a.host[i]) == lower(home_host[i]);
        }
        const long speech_port = a.port >= 0 ? a.port : (speech_tls ? 443 : 80);
        const long home_port = home.port != 0 ? (long)home.port : (home.tls ? 443 : 80);
        same = !a.userinfo && names && speech_port == home_port;
    }

    size_t pos = 0;
    char port_text[8];
    port_text[0] = '\0';
    if (home.port != 0) {
        (void)snprintf(port_text, sizeof port_text, ":%u", (unsigned)home.port);
    }
    if (!put(out, cap, &pos, home.tls ? "https://" : "http://", home.tls ? 8 : 7) ||
        !put(out, cap, &pos, home.host, strlen(home.host)) ||
        !put(out, cap, &pos, port_text, strlen(port_text)) || !put(out, cap, &pos, path, path_len) ||
        (query_len > 0 && (!put(out, cap, &pos, "?", 1) || !put(out, cap, &pos, query, query_len)))) {
        out[0] = '\0';
        return false;
    }
    if (rebased != NULL) {
        *rebased = !same;
    }
    return true;
}
