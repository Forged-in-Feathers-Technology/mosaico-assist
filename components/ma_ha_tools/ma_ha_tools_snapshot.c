/* ma_ha_tools_snapshot: see the header. Pure C plus cJSON. */
#include "ma_ha_tools_snapshot.h"

#include <stdio.h>
#include <string.h>

#include "cJSON.h"

#define TRAILER_RESERVE 40   /* room for the "+N more" line */

/* ---- text helpers ----------------------------------------------------------------------- */

/* The longest prefix of s (len bytes) of at most max bytes that does not split a UTF-8 sequence. */
static size_t utf8_prefix(const char *s, size_t len, size_t max)
{
    if (len <= max) {
        return len;
    }
    size_t n = max;
    while (n > 0 && ((unsigned char)s[n] & 0xC0) == 0x80) {
        n--;
    }
    return n;
}

/* Copy the YAML scalar [s, s+n) into dst (cap bytes): trimmed, one level of quotes removed,
 * control bytes replaced by spaces, cut on a code-point boundary. */
static void scalar_copy(const char *s, size_t n, char *dst, size_t cap)
{
    while (n > 0 && (*s == ' ' || *s == '\t')) {
        s++;
        n--;
    }
    while (n > 0 && (s[n - 1] == ' ' || s[n - 1] == '\t' || s[n - 1] == '\r')) {
        n--;
    }
    char tmp[128];
    size_t t = 0;
    const char quote = n >= 2 && (s[0] == '\'' || s[0] == '"') && s[n - 1] == s[0] ? s[0] : 0;
    size_t i = quote ? 1 : 0;
    const size_t end = quote ? n - 1 : n;
    for (; i < end && t < sizeof(tmp) - 1; i++) {
        char c = s[i];
        if (quote == '\'' && c == '\'' && i + 1 < end && s[i + 1] == '\'') {
            i++;
        } else if (quote == '"' && c == '\\' && i + 1 < end && (s[i + 1] == '"' || s[i + 1] == '\\')) {
            c = s[++i];
        }
        tmp[t++] = (unsigned char)c < 0x20 || c == 0x7F ? ' ' : c;
    }
    const size_t keep = utf8_prefix(tmp, t, cap - 1);
    memcpy(dst, tmp, keep);
    dst[keep] = '\0';
}

/* ---- the entry scanner ------------------------------------------------------------------ */

typedef struct {
    ma_ha_snap_entry_t e;
    bool open;
    bool has_name;
    bool domain_ok;
} cur_t;

typedef void (*entry_fn)(const ma_ha_snap_entry_t *e, void *ctx);

static bool domain_plain(const char *d)
{
    if (d[0] == '\0') {
        return false;
    }
    for (; *d != '\0'; d++) {
        if (!((*d >= 'a' && *d <= 'z') || (*d >= '0' && *d <= '9') || *d == '_')) {
            return false;
        }
    }
    return true;
}

static void cur_finish(cur_t *c, entry_fn fn, void *ctx)
{
    if (c->open && c->has_name && c->domain_ok) {
        if (c->e.state[0] == '\0') {
            strcpy(c->e.state, "unknown");
        }
        fn(&c->e, ctx);
    }
    memset(c, 0, sizeof(*c));
}

/* One "key: value" at s (n bytes) of the current entry. */
static void cur_key(cur_t *c, const char *s, size_t n)
{
    const char *colon = memchr(s, ':', n);
    if (colon == NULL) {
        return;
    }
    const size_t kn = (size_t)(colon - s);
    const char *v = colon + 1;
    const size_t vn = n - kn - 1;
    if (kn == 5 && memcmp(s, "names", 5) == 0) {
        scalar_copy(v, vn, c->e.name, sizeof(c->e.name));
        c->has_name = c->e.name[0] != '\0';
    } else if (kn == 6 && memcmp(s, "domain", 6) == 0) {
        scalar_copy(v, vn, c->e.domain, sizeof(c->e.domain));
        for (char *p = c->e.domain; *p != '\0'; p++) {
            if (*p >= 'A' && *p <= 'Z') {
                *p = (char)(*p - 'A' + 'a');
            }
        }
        /* a domain cut by the field size is not the domain: the entry is skipped */
        char full[48];
        scalar_copy(v, vn, full, sizeof(full));
        c->domain_ok = domain_plain(c->e.domain) && strlen(full) < sizeof(c->e.domain);
    } else if (kn == 5 && memcmp(s, "state", 5) == 0) {
        scalar_copy(v, vn, c->e.state, sizeof(c->e.state));
    } else if (kn == 5 && memcmp(s, "areas", 5) == 0) {
        scalar_copy(v, vn, c->e.area, sizeof(c->e.area));
    }
}

/* Walk the text (already unwrapped) and call fn for every valid entry. */
static void scan_text(const char *text, size_t len, entry_fn fn, void *ctx)
{
    cur_t cur;
    memset(&cur, 0, sizeof(cur));
    size_t pos = 0;
    while (pos < len) {
        const char *ls = text + pos;
        const char *nl = memchr(ls, '\n', len - pos);
        size_t ll = nl != NULL ? (size_t)(nl - ls) : len - pos;
        pos += ll + (nl != NULL ? 1 : 0);
        if (ll > 0 && ls[ll - 1] == '\r') {
            ll--;
        }
        if (ll >= 2 && ls[0] == '-' && ls[1] == ' ') {
            cur_finish(&cur, fn, ctx);
            cur.open = true;
            cur_key(&cur, ls + 2, ll - 2);
        } else if (cur.open && ll >= 3 && ls[0] == ' ' && ls[1] == ' ' && ls[2] != ' ' && ls[2] != '\t') {
            cur_key(&cur, ls + 2, ll - 2);   /* deeper lines (the attributes block) are dropped */
        }
    }
    cur_finish(&cur, fn, ctx);
}

/* The text of a GetLiveContext answer: the "result" string of the wrapper, or the bare text. NULL
 * (with *tree NULL) when the wrapper has no string result. The tree owns the text: delete it after. */
static const char *unwrap(const char *text, size_t len, cJSON **tree, size_t *out_len)
{
    *tree = NULL;
    size_t i = 0;
    while (i < len && (text[i] == ' ' || text[i] == '\n' || text[i] == '\r' || text[i] == '\t')) {
        i++;
    }
    if (i < len && text[i] == '{') {
        cJSON *root = cJSON_ParseWithLength(text + i, len - i);
        const cJSON *r = cJSON_GetObjectItemCaseSensitive(root, "result");
        if (!cJSON_IsString(r) || r->valuestring == NULL) {
            cJSON_Delete(root);
            return NULL;
        }
        *tree = root;
        *out_len = strlen(r->valuestring);
        return r->valuestring;
    }
    *out_len = len - i;
    return text + i;
}

/* ---- parse ------------------------------------------------------------------------------ */

static void add_entry(const ma_ha_snap_entry_t *e, void *ctx)
{
    ma_ha_snapshot_t *s = ctx;
    s->total++;
    if (s->count < MA_HA_SNAP_MAX_ENTRIES) {
        s->entries[s->count++] = *e;
    }
    for (size_t i = 0; i < s->n_domains; i++) {
        if (strcmp(s->domains[i], e->domain) == 0) {
            return;
        }
    }
    if (s->n_domains < MA_HA_SNAP_MAX_DOMAINS) {
        strcpy(s->domains[s->n_domains++], e->domain);
    } else {
        s->domains_overflow = true;
    }
}

int ma_ha_snapshot_parse(const char *text, size_t len, ma_ha_snapshot_t *out)
{
    if (text == NULL || out == NULL) {
        return -1;
    }
    memset(out, 0, sizeof(*out));
    cJSON *tree = NULL;
    size_t n = 0;
    const char *t = unwrap(text, len, &tree, &n);
    if (t != NULL) {
        scan_text(t, n, add_entry, out);
    }
    cJSON_Delete(tree);
    return (int)out->total;
}

size_t ma_ha_snapshot_domains(const ma_ha_snapshot_t *s, const char **out, size_t max)
{
    if (s == NULL || out == NULL) {
        return 0;
    }
    size_t n = 0;
    for (; n < s->n_domains && n < max; n++) {
        out[n] = s->domains[n];
    }
    return n;
}

/* ---- format ----------------------------------------------------------------------------- */

static int priority(const char *domain)
{
    if (strcmp(domain, "lock") == 0) {
        return 0;
    }
    if (strcmp(domain, "alarm_control_panel") == 0) {
        return 1;
    }
    if (strcmp(domain, "cover") == 0) {
        return 2;
    }
    return 3;
}

/* Emit whole entries in priority order while they fit limit bytes (excluding the NUL). Returns how
 * many were written; *len is the output length. */
static size_t emit_entries(const ma_ha_snapshot_t *s, char *out, size_t limit, size_t *len)
{
    size_t off = 0;
    size_t emitted = 0;
    out[0] = '\0';
    for (int pass = 0; pass < 4; pass++) {
        for (size_t i = 0; i < s->count; i++) {
            const ma_ha_snap_entry_t *e = &s->entries[i];
            if (priority(e->domain) != pass) {
                continue;
            }
            char line[160];
            int n;
            if (e->area[0] != '\0') {
                n = snprintf(line, sizeof(line), "%s: %s (%s) = %s\n", e->domain, e->name, e->area, e->state);
            } else {
                n = snprintf(line, sizeof(line), "%s: %s = %s\n", e->domain, e->name, e->state);
            }
            if (n < 0 || (size_t)n >= sizeof(line) || off + (size_t)n > limit) {
                *len = off;
                return emitted;   /* whole entries only: the first that does not fit ends the list */
            }
            memcpy(out + off, line, (size_t)n + 1);
            off += (size_t)n;
            emitted++;
        }
    }
    *len = off;
    return emitted;
}

int ma_ha_snapshot_format(const ma_ha_snapshot_t *s, char *out, size_t cap)
{
    if (s == NULL || out == NULL || cap < 64) {
        return -1;
    }
    size_t len = 0;
    size_t emitted = emit_entries(s, out, cap - 1, &len);
    if (emitted == s->total) {
        return (int)len;
    }
    emitted = emit_entries(s, out, cap - 1 - TRAILER_RESERVE, &len);
    const int n = snprintf(out + len, cap - len, "+%u more, use GetLiveContext\n", (unsigned)(s->total - emitted));
    if (n < 0 || (size_t)n >= cap - len) {
        out[len] = '\0';
        return (int)len;
    }
    return (int)len + n;
}

/* ---- the read line ---------------------------------------------------------------------- */

typedef struct {
    size_t n;
    ma_ha_snap_entry_t first;
} count_t;

static void count_entry(const ma_ha_snap_entry_t *e, void *ctx)
{
    count_t *c = ctx;
    if (c->n == 0) {
        c->first = *e;
    }
    c->n++;
}

static void put_field(char *dst, size_t cap, const char *src)
{
    const size_t keep = utf8_prefix(src, strlen(src), cap - 1);
    memcpy(dst, src, keep);
    dst[keep] = '\0';
}

bool ma_ha_snapshot_read_line(const char *args_json, const char *result_text, ma_ha_line_t *out)
{
    if (out == NULL || result_text == NULL) {
        return false;
    }
    count_t c;
    memset(&c, 0, sizeof(c));
    cJSON *tree = NULL;
    size_t n = 0;
    const char *t = unwrap(result_text, strlen(result_text), &tree, &n);
    if (t != NULL) {
        scan_text(t, n, count_entry, &c);
    }
    cJSON_Delete(tree);

    out->kind = MA_HA_LINE_READ;
    if (c.n == 1) {
        put_field(out->name, sizeof(out->name), c.first.name);
        put_field(out->outcome, sizeof(out->outcome), c.first.state);
        return true;
    }
    char filter[48] = "devices";
    cJSON *args = args_json != NULL ? cJSON_Parse(args_json) : NULL;
    static const char *const keys[] = {"name", "area", "floor", "domain"};
    for (size_t k = 0; k < sizeof(keys) / sizeof(keys[0]); k++) {
        const cJSON *v = cJSON_GetObjectItemCaseSensitive(args, keys[k]);
        if (cJSON_IsArray(v)) {
            v = cJSON_GetArrayItem(v, 0);
        }
        if (cJSON_IsString(v) && v->valuestring != NULL && v->valuestring[0] != '\0') {
            put_field(filter, sizeof(filter), v->valuestring);
            for (char *p = filter; *p != '\0'; p++) {
                if ((unsigned char)*p < 0x20 || *p == 0x7F) {
                    *p = ' ';
                }
            }
            break;
        }
    }
    cJSON_Delete(args);
    put_field(out->name, sizeof(out->name), filter);
    if (c.n == 0) {
        strcpy(out->outcome, "none found");
    } else {
        snprintf(out->outcome, sizeof(out->outcome), "%u found", (unsigned)c.n);
    }
    return true;
}
