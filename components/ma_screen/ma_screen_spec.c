/* Agent screen spec validator (UI-04, D-11). See include/ma_screen_spec.h for the contract. */
#include "ma_screen_spec.h"

#include <stdio.h>
#include <string.h>

#include "cJSON.h"

#define SCRATCH_MAX 512 /* sanitized length that still decides "over the cap" for every field */

typedef struct {
    ma_screen_sanitize_fn sanitize;
    uint32_t flags;
    char err[MA_SCR_ERR_MAX + 1];
} ctx_t;

static int fail(ctx_t *c, const char *msg)
{
    snprintf(c->err, sizeof(c->err), "%s", msg);
    return -1;
}

/* Sanitize into out (cap_chars + 1 bytes), cut with "..." when over cap_chars. */
static void put_str(ctx_t *c, const char *utf8, size_t cap_chars, char *out)
{
    char tmp[SCRATCH_MAX];
    size_t n = c->sanitize(utf8, tmp, sizeof(tmp));
    if (n > cap_chars) {
        memcpy(out, tmp, cap_chars - 3);
        memcpy(out + cap_chars - 3, "...", 4);
        c->flags |= MA_SCR_FLAG_TRUNCATED;
        return;
    }
    memcpy(out, tmp, n + 1);
}

static bool has_ink(const char *s)
{
    for (; *s != '\0'; s++) {
        if (*s != ' ') {
            return true;
        }
    }
    return false;
}

/* Numbers outside this range (and NaN) are not usable values: the face shows the empty marker. */
static bool usable(double v)
{
    return v >= -1e15 && v <= 1e15;
}

static const char *const KEYS[] = {"kind",  "title", "footer", "seconds", "text",    "items", "value",
                                   "min",   "max",   "unit",   "label",   "points",  "caption"};

static bool known_key(const char *k)
{
    for (size_t i = 0; i < sizeof(KEYS) / sizeof(KEYS[0]); i++) {
        if (strcmp(k, KEYS[i]) == 0) {
            return true;
        }
    }
    return false;
}

/* Optional string field: absent or null leaves out empty; any other type is an error. */
static int opt_str(ctx_t *c, const cJSON *root, const char *key, size_t cap_chars, char *out, const char *msg)
{
    const cJSON *f = cJSON_GetObjectItemCaseSensitive(root, key);
    if (f == NULL || cJSON_IsNull(f)) {
        return 0;
    }
    if (!cJSON_IsString(f) || f->valuestring == NULL) {
        return fail(c, msg);
    }
    put_str(c, f->valuestring, cap_chars, out);
    return 0;
}

static int parse_list(ctx_t *c, const cJSON *root, ma_screen_spec_t *out)
{
    const cJSON *items = cJSON_GetObjectItemCaseSensitive(root, "items");
    if (items == NULL || cJSON_IsNull(items)) {
        return 0;
    }
    if (!cJSON_IsArray(items)) {
        return fail(c, "items must be a list");
    }
    const cJSON *it;
    cJSON_ArrayForEach(it, items)
    {
        if (out->n_items >= MA_SCR_LIST_ITEMS) {
            c->flags |= MA_SCR_FLAG_TRUNCATED;
            break;
        }
        if (!cJSON_IsObject(it)) {
            return fail(c, "each item needs a label");
        }
        const cJSON *label = cJSON_GetObjectItemCaseSensitive(it, "label");
        if (!cJSON_IsString(label) || label->valuestring == NULL) {
            return fail(c, "each item needs a label");
        }
        ma_scr_item_t *dst = &out->items[out->n_items];
        put_str(c, label->valuestring, MA_SCR_LIST_LABEL_MAX, dst->label);
        const cJSON *value = cJSON_GetObjectItemCaseSensitive(it, "value");
        if (cJSON_IsString(value) && value->valuestring != NULL) {
            put_str(c, value->valuestring, MA_SCR_LIST_VALUE_MAX, dst->value);
        } else if (value != NULL && !cJSON_IsNull(value)) {
            return fail(c, "item value must be text");
        }
        out->n_items++;
    }
    return 0;
}

static int parse_seconds(ctx_t *c, const cJSON *root, ma_screen_spec_t *out)
{
    const cJSON *f = cJSON_GetObjectItemCaseSensitive(root, "seconds");
    out->seconds = MA_SCR_SECONDS_DEFAULT;
    if (f == NULL || cJSON_IsNull(f)) {
        return 0;
    }
    if (!cJSON_IsNumber(f)) {
        return fail(c, "seconds must be a number");
    }
    const double v = f->valuedouble;
    if (!(v >= 1.0)) {
        return 0; /* zero, negative or not a number: the default */
    }
    uint32_t s = v > MA_SCR_SECONDS_MAX ? MA_SCR_SECONDS_MAX : (uint32_t)v;
    out->seconds = s < MA_SCR_SECONDS_MIN ? MA_SCR_SECONDS_MIN : s;
    return 0;
}

static int parse_text(ctx_t *c, const cJSON *root, ma_screen_spec_t *out)
{
    if (opt_str(c, root, "text", MA_SCR_TEXT_MAX, out->text, "text must be text") != 0) {
        return -1;
    }
    if (!has_ink(out->text)) {
        return fail(c, "text is empty");
    }
    return 0;
}

static int parse_number(ctx_t *c, const cJSON *root, ma_screen_spec_t *out)
{
    const cJSON *v = cJSON_GetObjectItemCaseSensitive(root, "value");
    if (cJSON_IsNumber(v) && usable(v->valuedouble)) {
        out->has_value = true;
        out->value = v->valuedouble;
    }
    const cJSON *lo = cJSON_GetObjectItemCaseSensitive(root, "min");
    const cJSON *hi = cJSON_GetObjectItemCaseSensitive(root, "max");
    if (cJSON_IsNumber(lo) && cJSON_IsNumber(hi) && usable(lo->valuedouble) && usable(hi->valuedouble) &&
        hi->valuedouble > lo->valuedouble) {
        out->has_range = true;
        out->min = lo->valuedouble;
        out->max = hi->valuedouble;
    }
    if (opt_str(c, root, "unit", MA_SCR_UNIT_MAX, out->unit, "unit must be text") != 0) {
        return -1;
    }
    return opt_str(c, root, "label", MA_SCR_LABEL_MAX, out->label, "label must be text");
}

static int parse_chart(ctx_t *c, const cJSON *root, ma_screen_spec_t *out)
{
    const cJSON *pts = cJSON_GetObjectItemCaseSensitive(root, "points");
    if (pts != NULL && !cJSON_IsNull(pts)) {
        if (!cJSON_IsArray(pts)) {
            return fail(c, "points must be a list");
        }
        const cJSON *p;
        cJSON_ArrayForEach(p, pts)
        {
            if (!cJSON_IsNumber(p) || !usable(p->valuedouble)) {
                return fail(c, "points must be numbers");
            }
            if (out->n_points >= MA_SCR_CHART_POINTS) {
                c->flags |= MA_SCR_FLAG_TRUNCATED; /* the first 24 are kept */
                continue;
            }
            out->points[out->n_points++] = p->valuedouble;
        }
    }
    return opt_str(c, root, "label", MA_SCR_LABEL_MAX, out->label, "label must be text");
}

int ma_screen_spec_parse(const char *json, size_t len, ma_screen_sanitize_fn sanitize,
                         ma_screen_spec_t *out, uint32_t *flags, char *err, size_t err_cap)
{
    ctx_t c;
    memset(&c, 0, sizeof(c));
    c.sanitize = sanitize;
    int rc = -1;
    cJSON *root = NULL;
    if (flags != NULL) {
        *flags = 0;
    }
    if (json == NULL || out == NULL || sanitize == NULL) {
        fail(&c, "no spec");
        goto done;
    }
    memset(out, 0, sizeof(*out));
    root = cJSON_ParseWithLength(json, len);
    if (root == NULL) {
        fail(&c, "the spec is not valid JSON");
        goto done;
    }
    if (!cJSON_IsObject(root)) {
        fail(&c, "the spec must be an object");
        goto done;
    }
    for (const cJSON *f = root->child; f != NULL; f = f->next) {
        if (f->string == NULL || !known_key(f->string)) {
            fail(&c, "unknown field");
            goto done;
        }
    }
    const cJSON *kind = cJSON_GetObjectItemCaseSensitive(root, "kind");
    if (!cJSON_IsString(kind) || kind->valuestring == NULL) {
        fail(&c, "kind is required");
        goto done;
    }
    static const char *const names[] = {"text", "list", "number", "chart", "homie"};
    int k = -1;
    for (int i = 0; i < 5; i++) {
        if (strcmp(kind->valuestring, names[i]) == 0) {
            k = i;
        }
    }
    if (k < 0) {
        fail(&c, "unknown kind");
        goto done;
    }
    out->kind = (ma_scr_kind_t)k;
    if (opt_str(&c, root, "title", MA_SCR_TITLE_MAX, out->title, "title must be text") != 0 ||
        opt_str(&c, root, "footer", MA_SCR_FOOTER_MAX, out->footer, "footer must be text") != 0 ||
        parse_seconds(&c, root, out) != 0) {
        goto done;
    }
    int body = 0;
    switch (out->kind) {
    case MA_SCR_TEXT:
        body = parse_text(&c, root, out);
        break;
    case MA_SCR_LIST:
        body = parse_list(&c, root, out);
        break;
    case MA_SCR_NUMBER:
        body = parse_number(&c, root, out);
        break;
    case MA_SCR_CHART:
        body = parse_chart(&c, root, out);
        break;
    case MA_SCR_HOMIE:
        body = opt_str(&c, root, "caption", MA_SCR_CAPTION_MAX, out->caption, "caption must be text");
        break;
    }
    if (body != 0) {
        goto done;
    }
    rc = 0;
done:
    cJSON_Delete(root);
    if (flags != NULL) {
        *flags = rc == 0 ? c.flags : 0;
    }
    if (rc != 0 && out != NULL) {
        memset(out, 0, sizeof(*out));
    }
    if (err != NULL && err_cap > 0) {
        snprintf(err, err_cap, "%s", rc == 0 ? "" : c.err);
    }
    return rc;
}

/* Copy a formatted number out; 0 and an empty string when it does not fit cap. */
static size_t emit(const char *tmp, int n, char *out, size_t cap)
{
    if (out == NULL || cap == 0) {
        return 0;
    }
    if (n < 0 || (size_t)n + 1 > cap) {
        out[0] = '\0';
        return 0;
    }
    memcpy(out, tmp, (size_t)n + 1);
    return (size_t)n;
}

static double magnitude(double v, bool *neg)
{
    if (!usable(v)) {
        v = 0.0;
    }
    *neg = v < 0.0;
    return *neg ? -v : v;
}

static int print_number(char *tmp, size_t cap, double v)
{
    bool neg;
    const double a = magnitude(v, &neg);
    const uint64_t t = (uint64_t)(a * 10.0 + 0.5); /* tenths, half away from zero */
    if (t == 0) {
        neg = false;
    }
    if (t % 10 == 0) {
        return snprintf(tmp, cap, "%s%llu", neg ? "-" : "", (unsigned long long)(t / 10));
    }
    return snprintf(tmp, cap, "%s%llu.%llu", neg ? "-" : "", (unsigned long long)(t / 10),
                    (unsigned long long)(t % 10));
}

size_t ma_screen_fmt_number(double v, char *out, size_t cap)
{
    char tmp[48];
    return emit(tmp, print_number(tmp, sizeof(tmp), v), out, cap);
}

size_t ma_screen_fmt_axis(double v, char *out, size_t cap)
{
    char tmp[48];
    int n = print_number(tmp, sizeof(tmp), v);
    if (n >= 0 && n <= MA_SCR_AXIS_MAX) {
        return emit(tmp, n, out, cap);
    }
    bool neg;
    const double a = magnitude(v, &neg);
    uint64_t r = (uint64_t)(a + 0.5);
    if (r == 0) {
        neg = false;
    }
    n = snprintf(tmp, sizeof(tmp), "%s%llu", neg ? "-" : "", (unsigned long long)r);
    if (n >= 0 && n <= MA_SCR_AXIS_MAX) {
        return emit(tmp, n, out, cap);
    }
    static const struct {
        double unit;
        char suffix;
    } scale[] = {{1e3, 'k'}, {1e6, 'M'}, {1e9, 'G'}, {1e12, 'T'}};
    for (size_t i = 0; i < sizeof(scale) / sizeof(scale[0]); i++) {
        const uint64_t tenths = (uint64_t)(a / scale[i].unit * 10.0 + 0.5);
        if (i > 0 && tenths < 100 && tenths % 10 != 0) { /* 2.5M keeps its decimal */
            n = snprintf(tmp, sizeof(tmp), "%s%llu.%llu%c", neg ? "-" : "", (unsigned long long)(tenths / 10),
                         (unsigned long long)(tenths % 10), scale[i].suffix);
            return emit(tmp, n, out, cap);
        }
        r = (uint64_t)(a / scale[i].unit + 0.5);
        if (r <= 999 || i + 1 == sizeof(scale) / sizeof(scale[0])) {
            if (r > 999) {
                r = 999;
            }
            n = snprintf(tmp, sizeof(tmp), "%s%llu%c", neg ? "-" : "", (unsigned long long)r, scale[i].suffix);
            return emit(tmp, n, out, cap);
        }
    }
    return emit("", 0, out, cap);
}
