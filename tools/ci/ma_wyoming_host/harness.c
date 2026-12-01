/* Host harness for components/ma_wyoming, driven by tools/ci/test_ma_wyoming_host.py. Test data only.
 * Usage: harness SCRIPT   (one verb per line; # starts a comment)
 *
 *   init NAME...           (re)start the connection core with this satellite name
 *   feed FILE [CHUNK]      raw wire bytes from FILE, fed CHUNK bytes at a time (default all)
 *   played                 ma_wyo_conn_send_played
 *   stats                  STATS unknown=.. oversize=.. chunks=.. audio_bytes=.. bad=..
 *   pool CAP               restart the announcement pool with a slot cap of CAP samples
 *   peer URL IPV4|v6       URL host split and the D-23 peer check (URL / PEER lines; peer v6 = no IPv4)
 *   admit LIVE 0|1         ADMIT code; name MAC-HEX: NAME name|host; satstate: SAT off waiting added
 *   ingest begin R W C | write BYTES [COUNT] | end | read ID SAMPLES | release ID | abort | stats | state
 *                          drive the pool directly (ING lines); `feed` also routes into it
 * Output: WRITE <json> (header line, then the data when there is some), EVT <kind> ..., AUDIO <bytes>
 * (coalesced, flushed before any other line), FEED OK|CLOSE.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ma_wyo_conn.h"
#include "ma_wyo_peer.h"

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

/* The announcement pool, wired the way plan 04-13's glue will: AUDIO_START opens a slot, audio
 * bytes are copied in, AUDIO_STOP closes it. `pool CAP` restarts it with a new slot cap. */
#include "ma_wyo_ingest.h"

#define DEFAULT_CAP 661500u

static ma_wyo_ingest_t g_pool;
static int16_t *g_mem[2];
static uint32_t g_ramp; /* value of the next sample `ingest write` produces */

static void pool_start(size_t cap)
{
    free(g_mem[0]);
    free(g_mem[1]);
    g_mem[0] = calloc(cap + 1, sizeof(int16_t));
    g_mem[1] = calloc(cap + 1, sizeof(int16_t));
    ma_wyo_ingest_init(&g_pool, g_mem, cap);
}

static void extra_init(void) { pool_start(DEFAULT_CAP); }

static void extra_on_event(const ma_wyo_evt_t *e)
{
    if (e->kind == MA_WYO_EVT_AUDIO_START) {
        printf("ING begin %d\n", (int)ma_wyo_ingest_begin(&g_pool, e->rate, e->width, e->channels));
    } else if (e->kind == MA_WYO_EVT_AUDIO_STOP) {
        printf("ING end %u\n", (unsigned)ma_wyo_ingest_end(&g_pool));
    }
}

static void extra_on_audio(const uint8_t *pcm, size_t bytes) { ma_wyo_ingest_write(&g_pool, pcm, bytes); }

/* ingest begin R W C | write BYTES [COUNT] | end | read ID SAMPLES | release ID | abort | stats */
static void ingest_verb(char *rest)
{
    char *sub = strtok(rest, " ");
    char *a1 = strtok(NULL, " ");
    char *a2 = strtok(NULL, " ");
    char *a3 = strtok(NULL, " ");
    if (sub == NULL) {
        return;
    }
    if (strcmp(sub, "begin") == 0) {
        printf("ING begin %d\n", (int)ma_wyo_ingest_begin(&g_pool, (uint32_t)atol(a1), (uint8_t)atoi(a2), (uint8_t)atoi(a3)));
    } else if (strcmp(sub, "write") == 0) {
        const size_t bytes = (size_t)atol(a1);
        const int count = a2 != NULL ? atoi(a2) : 1;
        uint8_t *buf = malloc(bytes + 1);
        for (int c = 0; c < count; c++) {
            for (size_t k = 0; k + 1 < bytes; k += 2, g_ramp++) {
                buf[k] = (uint8_t)(g_ramp % 30000u & 0xFF);
                buf[k + 1] = (uint8_t)(g_ramp % 30000u >> 8);
            }
            if (bytes & 1u) {
                buf[bytes - 1] = 0; /* the odd byte: the next write completes it */
            }
            ma_wyo_ingest_write(&g_pool, buf, bytes);
        }
        free(buf);
    } else if (strcmp(sub, "end") == 0) {
        printf("ING end %u\n", (unsigned)ma_wyo_ingest_end(&g_pool));
    } else if (strcmp(sub, "read") == 0) {
        const size_t want = (size_t)atol(a2);
        int16_t *out = malloc((want + 1) * sizeof(int16_t));
        const size_t n = ma_wyo_ingest_read(&g_pool, (uint32_t)atol(a1), out, want);
        int ordered = 1;
        for (size_t k = 1; k < n; k++) {
            ordered &= (uint16_t)out[k] == (uint16_t)((out[k - 1] + 1) % 30000);
        }
        printf("ING read %zu first=%d last=%d ordered=%d\n", n, n ? out[0] : -1, n ? out[n - 1] : -1, ordered);
        free(out);
    } else if (strcmp(sub, "release") == 0) {
        ma_wyo_ingest_release(&g_pool, (uint32_t)atol(a1));
    } else if (strcmp(sub, "abort") == 0) {
        ma_wyo_ingest_abort(&g_pool);
    } else if (strcmp(sub, "stats") == 0) {
        printf("ING stats dropped_samples=%u dropped_announcements=%u refused_format=%u refused_busy=%u\n",
               (unsigned)g_pool.dropped_samples, (unsigned)g_pool.dropped_announcements,
               (unsigned)g_pool.refused_format, (unsigned)g_pool.refused_busy);
    } else if (strcmp(sub, "state") == 0) {
        printf("ING state %d %d\n", (int)g_pool.slot[0].state, (int)g_pool.slot[1].state);
    }
}

static int extra_verb(const char *verb, char *rest)
{
    if (strcmp(verb, "pool") == 0 && rest != NULL) {
        pool_start((size_t)atol(rest));
        g_ramp = 0;
        return 1;
    }
    if (strcmp(verb, "peer") == 0 && rest != NULL) { /* peer URL PEER-IPV4: the Local HA URL and the peer */
        char *url = strtok(rest, " ");
        char *peer = strtok(NULL, " ");
        char host[64];
        uint32_t ha = 0, pe = 0;
        const bool ok = ma_wyo_url_host(url, host, sizeof host, &ha);
        if (peer != NULL && strcmp(peer, "v6") != 0) {
            unsigned a, b, c, d;
            if (sscanf(peer, "%u.%u.%u.%u", &a, &b, &c, &d) == 4) {
                const uint8_t q[4] = {(uint8_t)a, (uint8_t)b, (uint8_t)c, (uint8_t)d};
                memcpy(&pe, q, 4);
            }
        }
        printf("URL %d host=%s ipv4=%u\n", ok ? 1 : 0, host, (unsigned)(ha != 0));
        printf("PEER %d\n", ma_wyo_peer_allowed(pe, ha) ? 1 : 0);
        return 1;
    }
    if (strcmp(verb, "admit") == 0 && rest != NULL) {
        const unsigned live = (unsigned)atoi(strtok(rest, " "));
        printf("ADMIT %d\n", (int)ma_wyo_admit(live, atoi(strtok(NULL, " ")) != 0));
        return 1;
    }
    if (strcmp(verb, "name") == 0 && rest != NULL) {
        uint8_t mac[6];
        for (int k = 0; k < 6; k++) {
            unsigned v = 0;
            sscanf(rest + 2 * k, "%2x", &v);
            mac[k] = (uint8_t)v;
        }
        char name[40], host[40];
        ma_wyo_device_name(mac, name, sizeof name, host, sizeof host);
        printf("NAME %s|%s\n", name, host);
        return 1;
    }
    if (strcmp(verb, "satstate") == 0) {
        printf("SAT %s %s %s\n", ma_wyo_sat_state_name(MA_WYO_SAT_OFF), ma_wyo_sat_state_name(MA_WYO_SAT_WAITING),
               ma_wyo_sat_state_name(MA_WYO_SAT_ADDED));
        return 1;
    }
    if (strcmp(verb, "mdnsretry") == 0 && rest != NULL) { /* mdnsretry FAILS LAST NOW */
        const uint32_t fails = (uint32_t)atol(strtok(rest, " "));
        const int64_t last = atoll(strtok(NULL, " "));
        const int64_t now = atoll(strtok(NULL, " "));
        printf("MDNS %s\n", ma_wyo_mdns_retry_due(fails, last, now) ? "due" : "wait");
        return 1;
    }
    if (strcmp(verb, "mdnsdelay") == 0 && rest != NULL) {
        printf("MDNSDELAY %u\n", (unsigned)ma_wyo_mdns_retry_delay_s((uint32_t)atol(rest)));
        return 1;
    }
    if (strcmp(verb, "ingest") == 0 && rest != NULL) {
        flush_audio();
        ingest_verb(rest);
        return 1;
    }
    return 0;
}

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
