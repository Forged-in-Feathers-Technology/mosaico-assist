/* Host harness for components/ma_wyoming, driven by tools/ci/test_ma_wyoming_host.py. Test data only.
 * Usage: harness SCRIPT   (one verb per line; # starts a comment)
 *
 *   init NAME...           (re)start the connection core with this satellite name
 *   feed FILE [CHUNK]      raw wire bytes from FILE, fed CHUNK bytes at a time (default all)
 *   played                 ma_wyo_conn_send_played
 *   stats                  STATS unknown=.. oversize=.. chunks=.. audio_bytes=.. bad=..
 * Output: WRITE <json> (header line, then the data when there is some), EVT <kind> ..., AUDIO <bytes>
 * (coalesced, flushed before any other line), FEED OK|CLOSE.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ma_wyo_conn.h"

static size_t g_audio_pending;

static void flush_audio(void)
{
    if (g_audio_pending > 0) {
        printf("AUDIO %zu\n", g_audio_pending);
        g_audio_pending = 0;
    }
}

static const char *const kind_names[] = {"DESCRIBE", "PING", "RUN_SATELLITE", "PAUSE_SATELLITE", "AUDIO_START",
                                         "AUDIO_STOP", "TIMER_STARTED", "TIMER_UPDATED", "TIMER_CANCELLED",
                                         "TIMER_FINISHED", "OTHER"};

static int op_write(void *ctx, const char *bytes, size_t len)
{
    (void)ctx;
    flush_audio();
    const char *nl = memchr(bytes, '\n', len);
    if (nl == NULL) {
        printf("WRITE-BAD no newline\n");
        return 0;
    }
    printf("WRITE %.*s\n", (int)(nl - bytes), bytes);
    const size_t rest = len - (size_t)(nl - bytes) - 1;
    if (rest > 0) {
        printf("WRITE %.*s\n", (int)rest, nl + 1);
    }
    return 0;
}

static void op_event(void *ctx, const ma_wyo_evt_t *e);
static void op_audio(void *ctx, const uint8_t *pcm, size_t bytes);

static ma_wyo_conn_t g_conn;
static const ma_wyo_conn_ops_t g_ops = {op_write, op_event, op_audio};

/* Task 1 stub: no announcement pool and no peer rules yet. */
static void extra_init(void) {}
static void extra_on_event(const ma_wyo_evt_t *e) { (void)e; }
static void extra_on_audio(const uint8_t *pcm, size_t bytes) { (void)pcm; (void)bytes; }
static int extra_verb(const char *verb, char *rest) { (void)verb; (void)rest; return 0; }

static void op_event(void *ctx, const ma_wyo_evt_t *e)
{
    (void)ctx;
    flush_audio();
    switch (e->kind) {
    case MA_WYO_EVT_AUDIO_START:
        printf("EVT AUDIO_START rate=%u width=%u channels=%u\n", (unsigned)e->rate, e->width, e->channels);
        break;
    case MA_WYO_EVT_TIMER_STARTED:
    case MA_WYO_EVT_TIMER_UPDATED:
    case MA_WYO_EVT_TIMER_CANCELLED:
    case MA_WYO_EVT_TIMER_FINISHED:
        printf("EVT %s id=%s total=%u active=%d name=%s\n", kind_names[e->kind], e->timer_id,
               (unsigned)e->total_seconds, e->is_active ? 1 : 0, e->timer_name);
        break;
    default:
        printf("EVT %s\n", kind_names[e->kind]);
        break;
    }
    extra_on_event(e);
}

static void op_audio(void *ctx, const uint8_t *pcm, size_t bytes)
{
    (void)ctx;
    g_audio_pending += bytes;
    extra_on_audio(pcm, bytes);
}

static int do_feed(const char *path, size_t chunk)
{
    FILE *f = fopen(path, "rb");
    if (f == NULL) {
        return 2;
    }
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    fseek(f, 0, SEEK_SET);
    uint8_t *buf = malloc((size_t)n + 1);
    if (buf == NULL || fread(buf, 1, (size_t)n, f) != (size_t)n) {
        fclose(f);
        free(buf);
        return 2;
    }
    fclose(f);
    if (chunk == 0 || chunk > (size_t)n) {
        chunk = (size_t)n;
    }
    ma_wyo_feed_t r = MA_WYO_FEED_OK;
    for (size_t off = 0; off < (size_t)n && r == MA_WYO_FEED_OK; off += chunk) {
        size_t m = (size_t)n - off < chunk ? (size_t)n - off : chunk;
        r = ma_wyo_conn_feed(&g_conn, buf + off, m);
    }
    free(buf);
    flush_audio();
    printf("FEED %s\n", r == MA_WYO_FEED_OK ? "OK" : "CLOSE");
    return 0;
}

int main(int argc, char **argv)
{
    if (argc < 2) {
        return 2;
    }
    FILE *s = fopen(argv[1], "r");
    if (s == NULL) {
        return 2;
    }
    ma_wyo_conn_init(&g_conn, "Mosaico Assist TEST", &g_ops, NULL);
    extra_init();
    char line[1024];
    while (fgets(line, sizeof line, s) != NULL) {
        line[strcspn(line, "\r\n")] = '\0';
        char *verb = strtok(line, " ");
        if (verb == NULL || verb[0] == '#') {
            continue;
        }
        char *rest = strtok(NULL, "");
        if (strcmp(verb, "init") == 0) {
            ma_wyo_conn_init(&g_conn, rest != NULL ? rest : "", &g_ops, NULL);
        } else if (strcmp(verb, "feed") == 0 && rest != NULL) {
            char *path = strtok(rest, " ");
            char *chunk = strtok(NULL, " ");
            if (do_feed(path, chunk != NULL ? (size_t)strtoul(chunk, NULL, 10) : 0) != 0) {
                return 2;
            }
        } else if (strcmp(verb, "played") == 0) {
            printf("PLAYED %d\n", ma_wyo_conn_send_played(&g_conn));
        } else if (strcmp(verb, "stats") == 0) {
            flush_audio();
            printf("STATS unknown=%u oversize=%u chunks=%u audio_bytes=%u bad=%u\n",
                   (unsigned)g_conn.counters.unknown, (unsigned)g_conn.counters.oversize,
                   (unsigned)g_conn.counters.chunks, (unsigned)g_conn.counters.audio_bytes,
                   (unsigned)g_conn.counters.bad);
        } else if (!extra_verb(verb, rest)) {
            fprintf(stderr, "unknown verb: %s\n", verb);
            return 2;
        }
    }
    flush_audio();
    fclose(s);
    return 0;
}
