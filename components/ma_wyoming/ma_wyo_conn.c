// SPDX-License-Identifier: Apache-2.0
/* Wyoming connection core (plan 04-02). See ma_wyo_conn.h. */
#include "ma_wyo_conn.h"

#include <stdio.h>
#include <string.h>

#include "cJSON.h"

#define ECHO_MAX 64  /* longest ping text echoed back; a longer one is answered with null */

/* ------------------------------------------------------------------------------------ replies */

/* The header line of a reply that carries `data_len` bytes of data (0: none). Every message this
 * device writes goes through here, so the three types below are the whole of its vocabulary. */
static int put_header(char *out, size_t cap, const char *type, size_t data_len)
{
    if (data_len > 0) {
        return snprintf(out, cap, "{\"type\": \"%s\", \"version\": \"" MA_WYO_VERSION "\", \"data_length\": %zu}\n",
                        type, data_len);
    }
    return snprintf(out, cap, "{\"type\": \"%s\", \"version\": \"" MA_WYO_VERSION "\"}\n", type);
}

static bool send_all(ma_wyo_conn_t *c, size_t n)
{
    if (c->ops.write == NULL || c->ops.write(c->ctx, c->out, n) != 0) {
        c->closed = true;
        return false;
    }
    return true;
}

/* Copy `s` into `d` for a JSON string, replacing the characters that need escaping with '_'. */
static void sanitize_name(char *d, size_t cap, const char *s)
{
    size_t k = 0;
    for (; s != NULL && s[k] != '\0' && k + 1 < cap; k++) {
        const unsigned char ch = (unsigned char)s[k];
        d[k] = (ch < 0x20 || ch == '"' || ch == '\\' || ch == 0x7f) ? '_' : (char)ch;
    }
    d[k] = '\0';
}

static bool reply_info(ma_wyo_conn_t *c)
{
    /* The shape spike 05 sent and Home Assistant adopted (wyoming 1.10.2 Info(satellite=...)): only
     * the name and the description differ. The "installed" flag is what makes HA offer the device. */
    char info[800];
    const int n = snprintf(
        info, sizeof info,
        "{\"asr\": [], \"tts\": [], \"handle\": [], \"intent\": [], \"wake\": [], \"mic\": [], \"snd\": [], "
        "\"satellite\": {\"name\": \"%s\", \"attribution\": {\"name\": \"mosaico-assist\", "
        "\"url\": \"\"}, \"installed\": true, \"description\": \"Mosaico Assist voice satellite\", "
        "\"version\": \"0.0.1\", \"area\": null, \"has_vad\": false, "
        "\"active_wake_words\": [], \"max_active_wake_words\": 1, \"supports_trigger\": false}}",
        c->name);
    if (n <= 0 || (size_t)n >= sizeof info) {
        return false;
    }
    const int head = put_header(c->out, sizeof c->out, "info", (size_t)n);
    if (head <= 0 || (size_t)head + (size_t)n >= sizeof c->out) {
        return false;
    }
    memcpy(c->out + head, info, (size_t)n);
    return send_all(c, (size_t)head + (size_t)n);
}

/* Append `s` to `d` as the inside of a JSON string; false when it does not fit. */
static bool json_escape(char *d, size_t cap, size_t *pos, const char *s)
{
    for (; *s != '\0'; s++) {
        const unsigned char ch = (unsigned char)*s;
        char tmp[8];
        size_t tl;
        if (ch == '"' || ch == '\\') {
            tmp[0] = '\\';
            tmp[1] = (char)ch;
            tl = 2;
        } else if (ch < 0x20) {
            tl = (size_t)snprintf(tmp, sizeof tmp, "\\u%04x", ch);
        } else {
            tmp[0] = (char)ch;
            tl = 1;
        }
        if (*pos + tl >= cap) {
            return false;
        }
        memcpy(d + *pos, tmp, tl);
        *pos += tl;
    }
    return true;
}

static bool reply_pong(ma_wyo_conn_t *c)
{
    char body[ECHO_MAX * 6 + 32];
    size_t bl = 0;
    const char *text = NULL;
    cJSON *root = (!c->data_cut && c->h.data_length > 0) ? cJSON_ParseWithLength(c->data, c->h.data_length) : NULL;
    if (root != NULL) {
        const cJSON *t = cJSON_GetObjectItemCaseSensitive(root, "text");
        if (cJSON_IsString(t) && t->valuestring != NULL && strlen(t->valuestring) <= ECHO_MAX) {
            text = t->valuestring;
        }
    }
    bool ok = true;
    if (text != NULL) {
        memcpy(body, "{\"text\": \"", 10);
        bl = 10;
        ok = json_escape(body, sizeof body - 3, &bl, text);
        if (ok) {
            memcpy(body + bl, "\"}", 2);
            bl += 2;
        }
    }
    if (text == NULL || !ok) {
        bl = (size_t)snprintf(body, sizeof body, "{\"text\": null}");
    }
    cJSON_Delete(root);
    const int head = put_header(c->out, sizeof c->out, "pong", bl);
    if (head <= 0 || (size_t)head + bl >= sizeof c->out) {
        return false;
    }
    memcpy(c->out + head, body, bl);
    return send_all(c, (size_t)head + bl);
}

int ma_wyo_conn_send_played(ma_wyo_conn_t *c)
{
    if (c == NULL || c->closed) {
        return -1;
    }
    const int head = put_header(c->out, sizeof c->out, "played", 0);
    if (head <= 0 || (size_t)head >= sizeof c->out) {
        return -1;
    }
    return send_all(c, (size_t)head) ? 0 : -1;
}

/* ------------------------------------------------------------------------------------ events */

/* Copy `s` into `d` (capacity `cap`, NUL included), cutting on a UTF-8 boundary. */
static void copy_utf8(char *d, size_t cap, const char *s)
{
    size_t n = strlen(s);
    if (n >= cap) {
        n = cap - 1;
        while (n > 0 && ((unsigned char)s[n] & 0xC0) == 0x80) {
            n--; /* s[n] would be the middle of a character: drop the whole character */
        }
    }
    memcpy(d, s, n);
    d[n] = '\0';
}

static void fill_timer(ma_wyo_conn_t *c, ma_wyo_evt_t *e)
{
    cJSON *root = (!c->data_cut && c->h.data_length > 0) ? cJSON_ParseWithLength(c->data, c->h.data_length) : NULL;
    if (root == NULL) {
        return;
    }
    const cJSON *id = cJSON_GetObjectItemCaseSensitive(root, "id");
    if (cJSON_IsString(id) && id->valuestring != NULL) {
        copy_utf8(e->timer_id, sizeof e->timer_id, id->valuestring);
    }
    const cJSON *name = cJSON_GetObjectItemCaseSensitive(root, "name");
    if (cJSON_IsString(name) && name->valuestring != NULL) {
        copy_utf8(e->timer_name, sizeof e->timer_name, name->valuestring);
    }
    const cJSON *total = cJSON_GetObjectItemCaseSensitive(root, "total_seconds");
    if (cJSON_IsNumber(total) && total->valuedouble >= 1.0) {
        e->total_seconds = total->valuedouble >= 4294967295.0 ? 0xFFFFFFFFu : (uint32_t)total->valuedouble;
    }
    if (e->kind == MA_WYO_EVT_TIMER_UPDATED) {
        e->is_active = cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(root, "is_active"));
    }
    cJSON_Delete(root);
}

static void fill_audio(ma_wyo_conn_t *c, ma_wyo_evt_t *e)
{
    cJSON *root = (!c->data_cut && c->h.data_length > 0) ? cJSON_ParseWithLength(c->data, c->h.data_length) : NULL;
    if (root == NULL) {
        return;
    }
    const cJSON *v = cJSON_GetObjectItemCaseSensitive(root, "rate");
    if (cJSON_IsNumber(v) && v->valuedouble >= 1.0 && v->valuedouble <= 4294967295.0) {
        e->rate = (uint32_t)v->valuedouble;
    }
    v = cJSON_GetObjectItemCaseSensitive(root, "width");
    if (cJSON_IsNumber(v) && v->valuedouble >= 1.0 && v->valuedouble <= 255.0) {
        e->width = (uint8_t)v->valuedouble;
    }
    v = cJSON_GetObjectItemCaseSensitive(root, "channels");
    if (cJSON_IsNumber(v) && v->valuedouble >= 1.0 && v->valuedouble <= 255.0) {
        e->channels = (uint8_t)v->valuedouble;
    }
    cJSON_Delete(root);
}

static void emit(ma_wyo_conn_t *c, const ma_wyo_evt_t *e)
{
    if (c->ops.event != NULL) {
        c->ops.event(c->ctx, e);
    }
}

/* A whole message (header, data, payload) has been consumed. */
static void dispatch(ma_wyo_conn_t *c)
{
    static const struct {
        const char *type;
        ma_wyo_evt_kind_t kind;
    } known[] = {
        {"describe", MA_WYO_EVT_DESCRIBE},
        {"ping", MA_WYO_EVT_PING},
        {"run-satellite", MA_WYO_EVT_RUN_SATELLITE},
        {"pause-satellite", MA_WYO_EVT_PAUSE_SATELLITE},
        {"audio-start", MA_WYO_EVT_AUDIO_START},
        {"audio-stop", MA_WYO_EVT_AUDIO_STOP},
        {"timer-started", MA_WYO_EVT_TIMER_STARTED},
        {"timer-updated", MA_WYO_EVT_TIMER_UPDATED},
        {"timer-cancelled", MA_WYO_EVT_TIMER_CANCELLED},
        {"timer-finished", MA_WYO_EVT_TIMER_FINISHED},
    };
    if (strcmp(c->h.type, "audio-chunk") == 0) {
        if (c->in_audio) {
            c->counters.chunks++;
        }
        return;
    }
    ma_wyo_evt_t e;
    memset(&e, 0, sizeof e);
    e.kind = MA_WYO_EVT_OTHER;
    bool found = false;
    for (size_t k = 0; k < sizeof known / sizeof known[0]; k++) {
        if (strcmp(c->h.type, known[k].type) == 0) {
            e.kind = known[k].kind;
            found = true;
            break;
        }
    }
    if (!found) {
        c->counters.unknown++;
        emit(c, &e);
        return;
    }
    switch (e.kind) {
    case MA_WYO_EVT_DESCRIBE:
        if (!reply_info(c)) {
            c->closed = true;
            return;
        }
        break;
    case MA_WYO_EVT_PING:
        if (!reply_pong(c)) {
            c->closed = true;
            return;
        }
        break;
    case MA_WYO_EVT_AUDIO_START:
        fill_audio(c, &e);
        c->in_audio = true;
        break;
    case MA_WYO_EVT_AUDIO_STOP:
        c->in_audio = false;
        break;
    case MA_WYO_EVT_TIMER_STARTED:
        e.is_active = true;
        fill_timer(c, &e);
        break;
    case MA_WYO_EVT_TIMER_UPDATED:
    case MA_WYO_EVT_TIMER_CANCELLED:
    case MA_WYO_EVT_TIMER_FINISHED:
        fill_timer(c, &e);
        break;
    default:
        break;
    }
    emit(c, &e);
}

/* ------------------------------------------------------------------------------------ feed */

void ma_wyo_conn_init(ma_wyo_conn_t *c, const char *satellite_name, const ma_wyo_conn_ops_t *ops, void *ctx)
{
    memset(c, 0, sizeof *c);
    if (ops != NULL) {
        c->ops = *ops;
    }
    c->ctx = ctx;
    char clean[sizeof c->name];
    sanitize_name(clean, sizeof clean, satellite_name != NULL ? satellite_name : "");
    copy_utf8(c->name, sizeof c->name, clean);
}

/* The header line is complete: parse it and choose the next state. */
static void header_done(ma_wyo_conn_t *c)
{
    const ma_wyo_status_t st = ma_wyo_parse_header(c->hdr, c->hdr_len, &c->h);
    c->hdr_len = 0;
    if (st == MA_WYO_LENGTH) {
        c->counters.oversize++;
        c->closed = true;
        return;
    }
    if (st != MA_WYO_OK) {
        c->counters.bad++;
        c->closed = true;
        return;
    }
    c->data_got = 0;
    c->payload_got = 0;
    c->data_cut = c->h.data_length > MA_WYO_KEEP_DATA;
    if (c->h.data_length > 0) {
        c->state = MA_WYO_ST_DATA;
    } else if (c->h.payload_length > 0) {
        c->state = MA_WYO_ST_PAYLOAD;
    } else {
        dispatch(c);
    }
}

ma_wyo_feed_t ma_wyo_conn_feed(ma_wyo_conn_t *c, const uint8_t *bytes, size_t len)
{
    size_t i = 0;
    while (i < len && !c->closed) {
        switch (c->state) {
        case MA_WYO_ST_HEADER: {
            const uint8_t b = bytes[i++];
            if (b == '\n') {
                header_done(c);
            } else if (c->hdr_len >= MA_WYO_MAX_HEADER) {
                c->counters.oversize++;
                c->closed = true;
            } else {
                c->hdr[c->hdr_len++] = (char)b;
            }
            break;
        }
        case MA_WYO_ST_DATA: {
            size_t n = len - i;
            if (n > c->h.data_length - c->data_got) {
                n = c->h.data_length - c->data_got;
            }
            if (c->data_got < MA_WYO_KEEP_DATA) {
                size_t keep = MA_WYO_KEEP_DATA - c->data_got;
                memcpy(c->data + c->data_got, bytes + i, n < keep ? n : keep);
            }
            c->data_got += (uint32_t)n;
            i += n;
            if (c->data_got == c->h.data_length) {
                if (c->h.payload_length > 0) {
                    c->state = MA_WYO_ST_PAYLOAD;
                } else {
                    c->state = MA_WYO_ST_HEADER;
                    dispatch(c);
                }
            }
            break;
        }
        case MA_WYO_ST_PAYLOAD: {
            size_t n = len - i;
            if (n > c->h.payload_length - c->payload_got) {
                n = c->h.payload_length - c->payload_got;
            }
            if (c->in_audio && strcmp(c->h.type, "audio-chunk") == 0) {
                if (c->ops.audio != NULL) {
                    c->ops.audio(c->ctx, bytes + i, n);
                }
                c->counters.audio_bytes += (uint32_t)n;
            }
            c->payload_got += (uint32_t)n;
            i += n;
            if (c->payload_got == c->h.payload_length) {
                c->state = MA_WYO_ST_HEADER;
                dispatch(c);
            }
            break;
        }
        }
    }
    return c->closed ? MA_WYO_FEED_CLOSE : MA_WYO_FEED_OK;
}
