// SPDX-License-Identifier: Apache-2.0
/*
 * Spike S5, stage 2 (plan 01-14, FND-04): can the board register as a Wyoming satellite in Home
 * Assistant? This is the device side: a TCP listener that answers `describe` with an info message
 * that declares an installed satellite, answers `ping` with `pong`, answers `audio-stop` with
 * `played`, and records which message types Home Assistant sends and when.
 *
 * What it never does (T-01-46, T-01-47):
 *   - open a microphone or any audio device: there is no audio code in this app. `audio-chunk`
 *     payloads are read in small steps into a fixed buffer, counted and thrown away;
 *   - buffer more than a bounded header line (WYO_MAX_HEADER) and WYO_KEEP_DATA bytes of data; a
 *     header, data or payload over its bound closes the connection;
 *   - log an address, a name of the peer, or any message content: lines are
 *     `WYOSPIKE event=.. rx_type=.. ms=..` (plus counters), nothing else;
 *   - serve more than WYO_MAX_CONN connections at once (a further one is accepted and closed).
 *     Home Assistant probes with a short connection while the satellite connection is held, so one
 *     connection is not enough; three are bounded.
 * Each connection has its own task and closes after WYO_IDLE_S of silence (Home Assistant pings
 * every 2 s).
 */
#include "wyoming_server.h"

#include <errno.h>
#include <inttypes.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "lwip/sockets.h"
#include "mdns.h"
#include "spike_base.h"
#include "wyoming_proto.h"

#define WYO_MAX_CONN 3
#define WYO_IDLE_S 10
#define WYO_SEND_S 5
#define WYO_CONN_STACK 6144
#define WYO_LISTEN_STACK 4096
#define RX_STEP 512
#define PING_LOG_EVERY 15 /* one ping line in fifteen (30 s) after the first three */

static const char *TAG = "wyo";

static int s_listen_fd = -1;
static volatile uint32_t s_active;
static uint32_t s_conns, s_rejected, s_refused;
static uint32_t s_rx[WYO_RX_AUDIO_STOP + 1];
static uint32_t s_audio_chunks, s_audio_bytes;
static bool s_marked_conn, s_marked_run;

#define BUMP(counter) __atomic_add_fetch(&(counter), 1u, __ATOMIC_RELAXED)

static int64_t now_ms(void)
{
    return esp_timer_get_time() / 1000;
}

/* The only log call of the spike. `rx` is a message type already checked for its shape. */
static void wlog(const char *event, const char *rx, const char *extra_fmt, ...) __attribute__((format(printf, 3, 4)));
static void wlog(const char *event, const char *rx, const char *extra_fmt, ...)
{
    char extra[160];
    extra[0] = '\0';
    if (extra_fmt != NULL && extra_fmt[0] != '\0') {
        va_list ap;
        va_start(ap, extra_fmt);
        vsnprintf(extra, sizeof extra, extra_fmt, ap);
        va_end(ap);
    }
    ESP_LOGI(TAG, "WYOSPIKE event=%s rx_type=%s ms=%" PRId64 "%s%s", event, rx != NULL ? rx : "-", now_ms(),
             extra[0] != '\0' ? " " : "", extra);
}

/* ------------------------------------------------------------------------- one connection */

typedef struct {
    int fd;
    uint8_t buf[RX_STEP];
    size_t pos, len;
} conn_t;

/* One byte, refilling the buffer as needed. -1 at the end, an error or an idle timeout. */
static int next_byte(conn_t *c)
{
    if (c->pos >= c->len) {
        const int n = recv(c->fd, c->buf, sizeof c->buf, 0);
        if (n <= 0) {
            return -1;
        }
        c->pos = 0;
        c->len = (size_t)n;
    }
    return c->buf[c->pos++];
}

/* A header line without its newline. Returns the length, -1 on close or timeout, -2 when the
 * line is longer than `cap` (nothing beyond `cap` is stored). */
static int read_line(conn_t *c, char *line, size_t cap)
{
    size_t n = 0;
    for (;;) {
        const int ch = next_byte(c);
        if (ch < 0) {
            return -1;
        }
        if (ch == '\n') {
            return (int)n;
        }
        if (n >= cap) {
            return -2;
        }
        line[n++] = (char)ch;
    }
}

/* Read `want` bytes into `dst` (when not NULL) or drop them. */
static bool take(conn_t *c, uint8_t *dst, size_t want)
{
    size_t done = 0;
    while (done < want) {
        const int ch = next_byte(c);
        if (ch < 0) {
            return false;
        }
        if (dst != NULL) {
            dst[done] = (uint8_t)ch;
        }
        done++;
    }
    return true;
}

static bool send_all(int fd, const char *data, size_t len)
{
    size_t sent = 0;
    while (sent < len) {
        const int n = send(fd, data + sent, len - sent, 0);
        if (n <= 0) {
            return false;
        }
        sent += (size_t)n;
    }
    return true;
}

static void note_rx(const wyo_header_t *h)
{
    const uint32_t n = BUMP(s_rx[h->kind]);
    switch (h->kind) {
    case WYO_RX_PING:
        if (n <= 3 || n % PING_LOG_EVERY == 0) {
            wlog("rx", h->type, "n=%" PRIu32, n);
        }
        break;
    case WYO_RX_AUDIO_CHUNK:
        __atomic_add_fetch(&s_audio_chunks, 1u, __ATOMIC_RELAXED);
        __atomic_add_fetch(&s_audio_bytes, h->payload_length, __ATOMIC_RELAXED);
        if (n == 1) {
            wlog("rx", h->type, "payload=%" PRIu32, h->payload_length);
        }
        break;
    case WYO_RX_AUDIO_STOP:
        wlog("rx", h->type, "chunks=%" PRIu32 " bytes=%" PRIu32, __atomic_load_n(&s_audio_chunks, __ATOMIC_RELAXED),
             __atomic_load_n(&s_audio_bytes, __ATOMIC_RELAXED));
        break;
    default:
        wlog("rx", h->type, "n=%" PRIu32, n);
        break;
    }
    if (h->kind == WYO_RX_RUN_SATELLITE && !s_marked_run) {
        s_marked_run = true;
        spike_mark("run");
    }
}

static void conn_task(void *arg)
{
    conn_t *c = calloc(1, sizeof *c);
    if (c == NULL) {
        close((int)(intptr_t)arg);
        __atomic_sub_fetch(&s_active, 1u, __ATOMIC_RELAXED);
        wlog("conn_failed", NULL, "why=memory");
        vTaskDelete(NULL);
        return;
    }
    c->fd = (int)(intptr_t)arg;
    char line[WYO_MAX_HEADER];
    char data[WYO_KEEP_DATA];
    char reply[WYO_REPLY_MAX];

    for (;;) {
        const int line_len = read_line(c, line, sizeof line);
        if (line_len < 0) {
            if (line_len == -2) {
                BUMP(s_refused);
                wlog("refused", NULL, "why=header_too_long");
            }
            break;
        }
        wyo_header_t h;
        const wyo_status_t st = wyoming_handle_line(line, (size_t)line_len, &h);
        if (st != WYO_OK) {
            BUMP(s_refused);
            wlog("refused", NULL, "why=%s", st == WYO_ERR_LENGTH ? "length" : "header");
            break;
        }
        const size_t kept = h.data_length < sizeof data ? h.data_length : sizeof data;
        if (!take(c, (uint8_t *)data, kept) || !take(c, NULL, h.data_length - kept) ||
            !take(c, NULL, h.payload_length)) {
            break;
        }
        note_rx(&h);
        const size_t n = wyoming_reply(&h, h.data_length == kept ? data : NULL, h.data_length == kept ? kept : 0,
                                       reply, sizeof reply);
        if (n > 0 && !send_all(c->fd, reply, n)) {
            break;
        }
    }
    shutdown(c->fd, SHUT_RDWR);
    close(c->fd);
    free(c);
    __atomic_sub_fetch(&s_active, 1u, __ATOMIC_RELAXED);
    wlog("conn_closed", NULL, "active=%" PRIu32, (uint32_t)s_active);
    vTaskDelete(NULL);
}

/* ---------------------------------------------------------------------------- the listener */

static void listen_task(void *arg)
{
    (void)arg;
    for (;;) {
        const int fd = accept(s_listen_fd, NULL, NULL);
        if (fd < 0) {
            vTaskDelay(pdMS_TO_TICKS(200));
            continue;
        }
        if (s_active >= WYO_MAX_CONN) {
            BUMP(s_rejected);
            close(fd);
            wlog("conn_rejected", NULL, "active=%" PRIu32, (uint32_t)s_active);
            continue;
        }
        const struct timeval rx_to = {.tv_sec = WYO_IDLE_S, .tv_usec = 0};
        const struct timeval tx_to = {.tv_sec = WYO_SEND_S, .tv_usec = 0};
        const int one = 1;
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &rx_to, sizeof rx_to);
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tx_to, sizeof tx_to);
        setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one); /* a pong is not held back */
        __atomic_add_fetch(&s_active, 1u, __ATOMIC_RELAXED);
        BUMP(s_conns);
        wlog("conn_open", NULL, "active=%" PRIu32 " total=%" PRIu32, (uint32_t)s_active, s_conns);
        if (!s_marked_conn) {
            s_marked_conn = true;
            spike_mark("conn");
        }
        if (xTaskCreate(conn_task, "wyo_conn", WYO_CONN_STACK, (void *)(intptr_t)fd, 5, NULL) != pdPASS) {
            close(fd);
            __atomic_sub_fetch(&s_active, 1u, __ATOMIC_RELAXED);
            wlog("conn_failed", NULL, "why=task");
        }
    }
}

esp_err_t wyoming_server_start(void)
{
    spike_mark("lis.pre");
    s_listen_fd = socket(AF_INET, SOCK_STREAM, IPPROTO_IP);
    if (s_listen_fd < 0) {
        wlog("listen_failed", NULL, "why=socket errno=%d", errno);
        return ESP_FAIL;
    }
    const int one = 1;
    setsockopt(s_listen_fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof addr);
    addr.sin_family = AF_INET;
    addr.sin_port = htons(WYO_PORT);
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    if (bind(s_listen_fd, (struct sockaddr *)&addr, sizeof addr) != 0 || listen(s_listen_fd, 2) != 0) {
        wlog("listen_failed", NULL, "why=bind errno=%d", errno);
        close(s_listen_fd);
        s_listen_fd = -1;
        return ESP_FAIL;
    }
    if (xTaskCreate(listen_task, "wyo_listen", WYO_LISTEN_STACK, NULL, 5, NULL) != pdPASS) {
        wlog("listen_failed", NULL, "why=task");
        return ESP_ERR_NO_MEM;
    }

    esp_err_t err = mdns_init();
    if (err == ESP_OK) {
        err = mdns_hostname_set(WYO_NAME);
    }
    if (err == ESP_OK) {
        err = mdns_instance_name_set(WYO_NAME);
    }
    if (err == ESP_OK) {
        err = mdns_service_add(WYO_NAME, "_wyoming", "_tcp", WYO_PORT, NULL, 0);
    }
    wlog("listening", NULL, "port=%d mdns_err=%d", WYO_PORT, (int)err);
    spike_mark("lis.post");
    return ESP_OK; /* the listener works without mDNS: Home Assistant can be given the address by hand */
}

void wyoming_server_log_stats(void)
{
    wlog("stats", NULL,
         "active=%" PRIu32 " conns=%" PRIu32 " rej=%" PRIu32 " refused=%" PRIu32 " describe=%" PRIu32
         " ping=%" PRIu32 " run=%" PRIu32 " chunks=%" PRIu32,
         (uint32_t)s_active, s_conns, s_rejected, s_refused, s_rx[WYO_RX_DESCRIBE], s_rx[WYO_RX_PING],
         s_rx[WYO_RX_RUN_SATELLITE], s_audio_chunks);
}
