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
    if (strcmp(kind->valuestring, "list") == 0) {
        out->kind = MA_SCR_LIST;
    } else {
        fail(&c, "unknown kind");
        goto done;
    }
    out->seconds = MA_SCR_SECONDS_DEFAULT;
    if (opt_str(&c, root, "title", MA_SCR_TITLE_MAX, out->title, "title must be text") != 0 ||
        opt_str(&c, root, "footer", MA_SCR_FOOTER_MAX, out->footer, "footer must be text") != 0) {
        goto done;
    }
    if (out->kind == MA_SCR_LIST && parse_list(&c, root, out) != 0) {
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

size_t ma_screen_fmt_number(double v, char *out, size_t cap)
{
    (void)v;
    if (out != NULL && cap > 0) {
        out[0] = '\0';
    }
    return 0;
}

size_t ma_screen_fmt_axis(double v, char *out, size_t cap)
{
    return ma_screen_fmt_number(v, out, cap);
}
