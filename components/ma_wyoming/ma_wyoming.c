// SPDX-License-Identifier: Apache-2.0
/*
 * ma_wyoming: socket and mDNS glue of the Wyoming satellite (plan 04-13). Every rule (framing,
 * what the device may say, admission, the announcement pool) comes from the pure modules of plan
 * 04-02; this file only moves bytes. Logs carry counts and codes, never an address (T-04-35).
 *
 * Tasks: one listener, and at most MA_WYO_MAX_CONNECTIONS connection workers. Each worker is created
 * the first time its slot is needed and then lives for the rest of the boot, waiting for a task
 * notification, so no task is ever deleted (a PSRAM-stack task cannot free itself cheaply). All
 * stacks are in PSRAM with an internal fallback, as ma_voice does (RESEARCH Pitfall 4).
 */
#include "ma_wyoming.h"

#include <errno.h>
#include <inttypes.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "lwip/netdb.h"
#include "lwip/sockets.h"
#include "ma_ha_cfg.h"
#include "ma_memprobe.h"
#include "ma_wyo_ingest.h"
#include "ma_wyo_proto.h"
#include "mdns.h"
#include "sdkconfig.h"

#define TAG "ma_wyoming"

#define RX_STEP 512            /* receive buffer per connection (RESEARCH Pitfall 4) */
#define IDLE_S 10              /* HA pings every 2 s; silence for this long closes the connection */
#define RECV_POLL_MS 250       /* recv wake-up, so a pending `played` is written promptly */
#define SEND_S 5
#define LISTEN_STACK 6144
#define WORKER_STACK 6144
#define TASK_PRIO 5
#define TICK_S 5               /* listener wake-up when nobody connects */
#define REFRESH_S 60

typedef struct {
    int idx;
    bool active;           /* guarded by s_lock */
    uint32_t gen;          /* guarded by s_lock; changes on every admitted connection */
    int fd;
    TaskHandle_t task;
    volatile uint32_t played_pending;
    /* Bench timing of the last `played` handed to this connection (s_lock): HA waits audio length +
     * 0.5 s from its own audio-stop for it, so the MAWYO played line shows how close the device came. */
    int64_t played_stop_us;
    uint32_t played_audio_ms;
    uint32_t played_ingest_ms;
    ma_wyo_conn_t core;
    uint8_t rx[RX_STEP];
} wyo_conn_t;

static ma_wyoming_cbs_t s_cbs;
static char s_name[24], s_host[24];
static SemaphoreHandle_t s_lock;
static wyo_conn_t *s_conn[MA_WYO_MAX_CONNECTIONS];
static bool s_started;
static volatile bool s_listening;
static volatile bool s_run_seen;
static volatile bool s_wifi_ok;
static volatile uint32_t s_ha_ip; /* resolved IPv4 of the Local HA address, network order; 0 = none */

static struct {
    uint32_t accepts, refused_peer, refused_full, conns, announces, timers, unknown;
} s_cnt;

/* The announcement pool: two PSRAM slots, allocated on the first audio-start and kept (HA-05, D-02).
 * One pool for both connections, guarded by s_lock. s_owner records which connection delivered the
 * announcement in each slot, by slot index and generation, so `played` goes to that connection only
 * and never to a later one that reuses the index. */
#define SLOT_SAMPLES ((size_t)CONFIG_MA_WYOMING_ANNOUNCE_MAX_S * 22050u)
typedef struct {
    bool valid;
    uint8_t conn;
    uint32_t gen;
    int64_t start_us;      /* audio-start and audio-stop received (bench timing only) */
    int64_t stop_us;
} owner_t;
static ma_wyo_ingest_t s_pool;
static int16_t *s_mem[2];
static bool s_pool_ready;
static owner_t s_owner[2];
static bool s_open_valid; /* the FILLING slot belongs to connection s_open_conn / s_open_gen */
static uint8_t s_open_conn;
static uint32_t s_open_gen;
static int64_t s_open_start_us;

#define BUMP(field) __atomic_add_fetch(&(field), 1u, __ATOMIC_RELAXED)

static int64_t now_s(void)
{
    return esp_timer_get_time() / 1000000;
}

/* ----------------------------------------------------------------------------- tasks */

static BaseType_t spawn(TaskFunction_t fn, const char *name, uint32_t stack, void *arg, TaskHandle_t *out)
{
    BaseType_t ok = pdFAIL;
#if CONFIG_FREERTOS_TASK_CREATE_ALLOW_EXT_MEM
    ok = xTaskCreatePinnedToCoreWithCaps(fn, name, stack, arg, TASK_PRIO, out, tskNO_AFFINITY,
                                         MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
#endif
    if (ok != pdPASS) {
        ok = xTaskCreate(fn, name, stack, arg, TASK_PRIO, out);
    }
    return ok;
}

static void *big_alloc(size_t bytes)
{
    void *p = heap_caps_calloc(1, bytes, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    return p != NULL ? p : heap_caps_calloc(1, bytes, MALLOC_CAP_8BIT);
}

/* ----------------------------------------------------------------------- one connection */

static int op_write(void *ctx, const char *bytes, size_t len)
{
    const wyo_conn_t *c = ctx;
    size_t sent = 0;
    while (sent < len) {
        const int n = send(c->fd, bytes + sent, len - sent, 0);
        if (n <= 0) {
            return -1;
        }
        sent += (size_t)n;
    }
    return 0;
}

/* Slot index holding announcement `id` (READY or PLAYING), -1 when none. s_lock held. */
static int slot_of(uint32_t id)
{
    for (int k = 0; id != 0 && k < 2; k++) {
        if ((s_pool.slot[k].state == MA_WYO_SLOT_READY || s_pool.slot[k].state == MA_WYO_SLOT_PLAYING) &&
            s_pool.slot[k].id == id) {
            return k;
        }
    }
    return -1;
}

static bool pool_ensure(void)
{
    if (s_pool_ready) {
        return true;
    }
    for (int k = 0; k < 2; k++) {
        s_mem[k] = heap_caps_malloc(SLOT_SAMPLES * sizeof(int16_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
        if (s_mem[k] == NULL) {
            if (k == 1) {
                heap_caps_free(s_mem[0]);
                s_mem[0] = NULL;
            }
            ESP_LOGW(TAG, "announce pool: no PSRAM");
            return false;
        }
    }
    ma_wyo_ingest_init(&s_pool, s_mem, SLOT_SAMPLES);
    s_pool_ready = true;
    return true;
}

static bool owns_open(const wyo_conn_t *c)
{
    return s_open_valid && s_open_conn == c->idx && s_open_gen == c->gen;
}

static void cancel_ids(const uint32_t *ids, int n)
{
    for (int i = 0; i < n; i++) {
        if (s_cbs.on_announce_cancel != NULL) {
            s_cbs.on_announce_cancel(ids[i], s_cbs.ctx);
        }
    }
}

static void announce_begin(wyo_conn_t *c, const ma_wyo_evt_t *e)
{
    uint32_t gone[2];
    int ng = 0;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (pool_ensure()) {
        uint32_t before[2] = {0, 0};
        for (int k = 0; k < 2; k++) {
            before[k] = s_pool.slot[k].state == MA_WYO_SLOT_READY ? s_pool.slot[k].id : 0;
        }
        const int32_t idx = ma_wyo_ingest_begin(&s_pool, e->rate, e->width, e->channels);
        for (int k = 0; k < 2; k++) { /* a waiting announcement a newer one displaced is gone */
            if (before[k] != 0 && slot_of(before[k]) < 0) {
                gone[ng++] = before[k];
            }
        }
        s_open_valid = idx >= 0;
        if (idx >= 0) {
            s_open_conn = c->idx;
            s_open_gen = c->gen;
            s_open_start_us = esp_timer_get_time();
            s_owner[idx].valid = false;
        }
    }
    xSemaphoreGive(s_lock);
    cancel_ids(gone, ng);
}

static void announce_audio(wyo_conn_t *c, const uint8_t *pcm, size_t bytes)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (s_pool_ready && owns_open(c)) {
        ma_wyo_ingest_write(&s_pool, pcm, bytes); /* copied at read speed; nothing waits on playback */
    }
    xSemaphoreGive(s_lock);
}

static void announce_end(wyo_conn_t *c)
{
    uint32_t id = 0, rate = 0, samples = 0;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (s_pool_ready && owns_open(c)) {
        id = ma_wyo_ingest_end(&s_pool);
        s_open_valid = false;
        const int k = slot_of(id);
        if (k >= 0) {
            s_owner[k] = (owner_t){.valid = true, .conn = c->idx, .gen = c->gen, .start_us = s_open_start_us,
                                   .stop_us = esp_timer_get_time()};
            rate = s_pool.slot[k].rate;
            samples = (uint32_t)s_pool.slot[k].samples;
        }
    }
    xSemaphoreGive(s_lock);
    if (id == 0) {
        return;
    }
    BUMP(s_cnt.announces);
    if (s_cbs.on_announce_ready != NULL) {
        s_cbs.on_announce_ready(id, rate, samples, s_cbs.ctx);
    } else {
        ma_wyoming_announce_finished(id, false); /* nobody to play it: release at once */
    }
}

static void op_event(void *ctx, const ma_wyo_evt_t *e)
{
    wyo_conn_t *c = ctx;
    switch (e->kind) {
    case MA_WYO_EVT_RUN_SATELLITE:
        s_run_seen = true;
        break;
    case MA_WYO_EVT_AUDIO_START:
        announce_begin(c, e);
        break;
    case MA_WYO_EVT_AUDIO_STOP:
        announce_end(c);
        break;
    case MA_WYO_EVT_TIMER_STARTED:
    case MA_WYO_EVT_TIMER_UPDATED:
    case MA_WYO_EVT_TIMER_CANCELLED:
    case MA_WYO_EVT_TIMER_FINISHED:
        BUMP(s_cnt.timers);
        if (s_cbs.on_timer != NULL) {
            s_cbs.on_timer(e, s_cbs.ctx); /* the callback only posts to the hub and returns */
        }
        break;
    default:
        break;
    }
}

static void op_audio(void *ctx, const uint8_t *pcm, size_t bytes)
{
    announce_audio(ctx, pcm, bytes);
}

/* The connection ended: an announcement still filling is aborted, and a READY one it delivered that
 * never started is withdrawn (one that is PLAYING finishes; its `played` then has no connection). */
static void conn_closed(wyo_conn_t *c)
{
    uint32_t gone[2];
    int ng = 0;
    __atomic_add_fetch(&s_cnt.unknown, c->core.counters.unknown, __ATOMIC_RELAXED);
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (s_pool_ready) {
        if (owns_open(c)) {
            ma_wyo_ingest_abort(&s_pool);
            s_open_valid = false;
        }
        for (int k = 0; k < 2; k++) {
            if (s_owner[k].valid && s_owner[k].conn == c->idx && s_owner[k].gen == c->gen &&
                s_pool.slot[k].state == MA_WYO_SLOT_READY) {
                gone[ng++] = s_pool.slot[k].id;
                ma_wyo_ingest_release(&s_pool, s_pool.slot[k].id);
                s_owner[k].valid = false;
            }
        }
    }
    c->active = false;
    xSemaphoreGive(s_lock);
    cancel_ids(gone, ng);
}

/* One line per `played` written: HA gives up audio_ms + 500 ms after it wrote audio-stop, which is
 * no later than ingest end, so stop_to_played_ms above audio_ms + 500 was certainly too late. */
static void log_played(const wyo_conn_t *c)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const int64_t stop_us = c->played_stop_us;
    const uint32_t audio_ms = c->played_audio_ms;
    const uint32_t ingest_ms = c->played_ingest_ms;
    xSemaphoreGive(s_lock);
    ESP_LOGI(TAG, "MAWYO played audio_ms=%" PRIu32 " ingest_ms=%" PRIu32 " stop_to_played_ms=%" PRIu32, audio_ms,
             ingest_ms, (uint32_t)((esp_timer_get_time() - stop_us) / 1000));
}

static void serve(wyo_conn_t *c)
{
    static const ma_wyo_conn_ops_t ops = {.write = op_write, .event = op_event, .audio = op_audio};
    ma_wyo_conn_init(&c->core, s_name, &ops, c);
    int64_t last_rx = now_s();
    for (;;) {
        while (__atomic_load_n(&c->played_pending, __ATOMIC_ACQUIRE) > 0) {
            __atomic_sub_fetch(&c->played_pending, 1u, __ATOMIC_ACQ_REL);
            if (ma_wyo_conn_send_played(&c->core) != 0) {
                return;
            }
            log_played(c);
        }
        const int n = recv(c->fd, c->rx, sizeof c->rx, 0);
        if (n > 0) {
            last_rx = now_s();
            if (ma_wyo_conn_feed(&c->core, c->rx, (size_t)n) != MA_WYO_FEED_OK) {
                return;
            }
        } else if (n == 0) {
            return;
        } else if (errno == EAGAIN || errno == EWOULDBLOCK) {
            if (now_s() - last_rx > IDLE_S) {
                return;
            }
        } else {
            return;
        }
    }
}

static void worker_task(void *arg)
{
    wyo_conn_t *c = arg;
    for (;;) {
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        serve(c);
        shutdown(c->fd, SHUT_RDWR);
        close(c->fd);
        c->fd = -1;
        conn_closed(c);
    }
}

/* Hand an accepted socket to a free worker. False when none could take it (the caller closes). */
static bool dispatch(int fd)
{
    wyo_conn_t *c = NULL;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    for (int i = 0; i < MA_WYO_MAX_CONNECTIONS && c == NULL; i++) {
        if (s_conn[i] == NULL || !s_conn[i]->active) {
            if (s_conn[i] == NULL) {
                s_conn[i] = big_alloc(sizeof *s_conn[i]);
                if (s_conn[i] == NULL) {
                    break;
                }
                s_conn[i]->idx = i;
            }
            c = s_conn[i];
        }
    }
    if (c != NULL) {
        c->active = true;
        c->gen++;
        c->fd = fd;
        c->played_pending = 0;
    }
    xSemaphoreGive(s_lock);
    if (c == NULL) {
        return false;
    }
    if (c->task == NULL && spawn(worker_task, "ma_wyo_conn", WORKER_STACK, c, &c->task) != pdPASS) {
        c->task = NULL;
        xSemaphoreTake(s_lock, portMAX_DELAY);
        c->active = false;
        xSemaphoreGive(s_lock);
        return false;
    }
    xTaskNotifyGive(c->task);
    return true;
}

static unsigned live_count(void)
{
    unsigned n = 0;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    for (int i = 0; i < MA_WYO_MAX_CONNECTIONS; i++) {
        n += (s_conn[i] != NULL && s_conn[i]->active) ? 1u : 0u;
    }
    xSemaphoreGive(s_lock);
    return n;
}

/* ----------------------------------------------------------------------- the listener */

static bool wifi_up(void)
{
    esp_netif_t *sta = esp_netif_get_handle_from_ifkey("WIFI_STA_DEF");
    esp_netif_ip_info_t ip;
    return sta != NULL && esp_netif_get_ip_info(sta, &ip) == ESP_OK && ip.ip.addr != 0;
}

static bool s_mdns_ready, s_advertised, s_mdns_ever_ok;
static uint32_t s_mdns_fails;
static int64_t s_mdns_last_try_s;
static void log_counters(void);

static void mdns_up(void)
{
    if (s_mdns_ready) {
        return;
    }
    s_mdns_last_try_s = now_s();
    esp_err_t err = mdns_init();
    if (err == ESP_ERR_INVALID_STATE) {
        err = ESP_OK; /* another component started mDNS first: reuse it */
    }
    if (err == ESP_OK) {
        err = mdns_hostname_set(s_host);
    }
    if (err == ESP_OK) {
        err = mdns_instance_name_set(s_name);
    }
    s_mdns_ready = err == ESP_OK;
    if (s_mdns_ready) {
        s_mdns_fails = 0; /* D-16: the schedule starts over if mDNS is ever lost and re-tried */
        s_mdns_ever_ok = true;
    } else {
        s_mdns_fails++;
    }
    ESP_LOGI(TAG, "mdns ready=%d err=%d", s_mdns_ready ? 1 : 0, (int)err);
}

static void advertise(bool want)
{
    if (!s_mdns_ready || want == s_advertised) {
        return;
    }
    if (want) {
        const esp_err_t err = mdns_service_add(s_name, "_wyoming", "_tcp", MA_WYO_PORT, NULL, 0);
        s_advertised = err == ESP_OK;
        ESP_LOGI(TAG, "advertise err=%d", (int)err);
    } else {
        mdns_service_remove("_wyoming", "_tcp");
        s_advertised = false;
    }
}

/* The IPv4 of the Local Home Assistant address, read from the stored config on every call. A literal
 * is used as is; a name goes through getaddrinfo at most once per REFRESH_S (once per RETRY_S while
 * it does not resolve) and the answer is cached with its time. 0 when there is no usable address.
 * Listener task only. */
#define RETRY_S 5
static uint32_t local_ip(void)
{
    static ma_ha_cfg_view_t view;
    static struct {
        char host[64];
        uint32_t ip;
        int64_t at_s;
    } cache;
    uint32_t ip = 0;
    char host[64];
    uint32_t literal = 0;
    if (ma_ha_cfg_get(&view) == ESP_OK && ma_wyo_url_host(view.url_local, host, sizeof host, &literal)) {
        if (literal != 0) {
            ip = literal;
        } else {
            const int64_t t = now_s();
            if (strcmp(host, cache.host) == 0 && t - cache.at_s < (cache.ip != 0 ? REFRESH_S : RETRY_S)) {
                ip = cache.ip;
            } else {
                const struct addrinfo hints = {.ai_family = AF_INET, .ai_socktype = SOCK_STREAM};
                struct addrinfo *res = NULL;
                if (getaddrinfo(host, NULL, &hints, &res) == 0 && res != NULL && res->ai_family == AF_INET) {
                    ip = ((const struct sockaddr_in *)res->ai_addr)->sin_addr.s_addr;
                }
                if (res != NULL) {
                    freeaddrinfo(res);
                }
                snprintf(cache.host, sizeof cache.host, "%s", host);
                cache.ip = ip;
                cache.at_s = t;
            }
        }
    }
    memset(view.url_local, 0, sizeof view.url_local);
    if (ip != s_ha_ip) {
        s_run_seen = false; /* a different Home Assistant has not added this device yet */
        s_ha_ip = ip;
    }
    return ip;
}

/* Wi-Fi, address and advertisement, every REFRESH_S; the counters line once a minute while a
 * connection is open. Nothing is advertised without a Local address (D-23). */
static void tick(void)
{
    static int64_t last_refresh = -REFRESH_S, last_log;
    const int64_t t = now_s();
    if (!s_mdns_ready && ma_wyo_mdns_retry_due(s_mdns_fails, s_mdns_last_try_s, t)) {
        mdns_up();
        if (s_mdns_ready) {
            last_refresh = t - REFRESH_S; /* D-16: advertise now, not at the next refresh */
        }
    }
    if (t - last_refresh >= REFRESH_S) {
        last_refresh = t;
        s_wifi_ok = wifi_up();
        advertise(s_wifi_ok && local_ip() != 0);
    }
    if (t - last_log >= 60 && live_count() > 0) {
        last_log = t;
        log_counters();
    }
}

static void log_counters(void)
{
    char line[256];
    ma_wyoming_format_mawyo(line, sizeof line);
    ESP_LOGI(TAG, "%s", line);
}

static int listen_socket(void)
{
    const int fd = socket(AF_INET, SOCK_STREAM, IPPROTO_IP);
    if (fd < 0) {
        return -1;
    }
    const int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof addr);
    addr.sin_family = AF_INET;
    addr.sin_port = htons(MA_WYO_PORT);
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    if (bind(fd, (struct sockaddr *)&addr, sizeof addr) != 0 || listen(fd, 2) != 0) {
        close(fd);
        return -1;
    }
    const struct timeval to = {.tv_sec = TICK_S, .tv_usec = 0};
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &to, sizeof to);
    return fd;
}

static void listener_task(void *arg)
{
    (void)arg;
    ma_mem_mark("wyo.lis.pre");
    while (!wifi_up()) {
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
    mdns_up();
    int lfd = -1;
    while ((lfd = listen_socket()) < 0) {
        ESP_LOGW(TAG, "listen failed, retry");
        vTaskDelay(pdMS_TO_TICKS(5000));
    }
    s_listening = true;
    ma_mem_mark("wyo.lis.post");
    bool marked_conn = false;
    uint32_t refusals = 0;
    for (;;) {
        tick();
        const int fd = accept(lfd, NULL, NULL);
        if (fd < 0) {
            if (errno != EAGAIN && errno != EWOULDBLOCK) {
                vTaskDelay(pdMS_TO_TICKS(200));
            }
            continue;
        }
        BUMP(s_cnt.accepts);
        /* D-23: only the host of the Local address, only IPv4, on every accept */
        uint32_t peer = 0;
        struct sockaddr_in pa;
        socklen_t pl = sizeof pa;
        if (getpeername(fd, (struct sockaddr *)&pa, &pl) == 0 && pa.sin_family == AF_INET) {
            peer = pa.sin_addr.s_addr;
        }
        const ma_wyo_admit_t verdict = ma_wyo_admit(live_count(), ma_wyo_peer_allowed(peer, local_ip()));
        if (verdict != MA_WYO_ADMIT_OK) {
            if (verdict == MA_WYO_ADMIT_PEER) {
                BUMP(s_cnt.refused_peer);
            } else {
                BUMP(s_cnt.refused_full);
            }
            close(fd);
            if (++refusals % 10 == 0) {
                log_counters();
            }
            continue;
        }
        const struct timeval rx_to = {.tv_sec = 0, .tv_usec = RECV_POLL_MS * 1000};
        const struct timeval tx_to = {.tv_sec = SEND_S, .tv_usec = 0};
        const int one = 1;
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &rx_to, sizeof rx_to);
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tx_to, sizeof tx_to);
        setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one); /* a pong is not held back */
        if (dispatch(fd)) {
            BUMP(s_cnt.conns);
            if (!marked_conn) {
                marked_conn = true;
                ma_mem_mark("wyo.conn");
            }
        } else {
            close(fd);
        }
    }
}

/* ------------------------------------------------------------------------------- API */

esp_err_t ma_wyoming_start(const ma_wyoming_cbs_t *cbs)
{
    if (s_started) {
        return ESP_ERR_INVALID_STATE;
    }
    if (cbs != NULL) {
        s_cbs = *cbs;
    }
    s_lock = xSemaphoreCreateMutex();
    if (s_lock == NULL) {
        return ESP_ERR_NO_MEM;
    }
    uint8_t mac[6] = {0};
    esp_read_mac(mac, ESP_MAC_WIFI_STA);
    ma_wyo_device_name(mac, s_name, sizeof s_name, s_host, sizeof s_host);
    if (spawn(listener_task, "ma_wyo_listen", LISTEN_STACK, NULL, NULL) != pdPASS) {
        ESP_LOGE(TAG, "start: no task");
        return ESP_ERR_NO_MEM;
    }
    s_started = true;
    return ESP_OK;
}

ma_wyo_sat_state_t ma_wyoming_state(void)
{
    if (!s_listening || !s_wifi_ok || s_ha_ip == 0) {
        return MA_WYO_SAT_OFF;
    }
    return s_run_seen ? MA_WYO_SAT_ADDED : MA_WYO_SAT_WAITING;
}

const char *ma_wyoming_device_name(void)
{
    return s_name;
}

int ma_wyoming_format_mawyo(char *out, size_t cap)
{
    uint32_t dropped_samples = 0, dropped_announcements = 0;
    if (s_lock != NULL) {
        xSemaphoreTake(s_lock, portMAX_DELAY);
        dropped_samples = s_pool.dropped_samples;
        dropped_announcements = s_pool.dropped_announcements;
        xSemaphoreGive(s_lock);
    }
    return snprintf(out, cap,
                    "MAWYO accepts=%" PRIu32 " refused_peer=%" PRIu32 " refused_full=%" PRIu32 " conns=%" PRIu32
                    " announces=%" PRIu32 " dropped_samples=%" PRIu32 " dropped_announcements=%" PRIu32
                    " timers=%" PRIu32 " unknown=%" PRIu32 " mdns_ok=%d mdns_fails=%" PRIu32,
                    s_cnt.accepts, s_cnt.refused_peer, s_cnt.refused_full, s_cnt.conns, s_cnt.announces,
                    dropped_samples, dropped_announcements, s_cnt.timers, s_cnt.unknown, s_mdns_ever_ok ? 1 : 0,
                    s_mdns_fails);
}

size_t ma_wyoming_announce_read(uint32_t id, int16_t *out, size_t samples)
{
    size_t n = 0;
    if (s_lock == NULL) {
        return 0;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (s_pool_ready) {
        n = ma_wyo_ingest_read(&s_pool, id, out, samples);
    }
    xSemaphoreGive(s_lock);
    return n;
}

void ma_wyoming_announce_finished(uint32_t id, bool played)
{
    if (s_lock == NULL) {
        return;
    }
    const char *unsent = NULL; /* why no `played` goes out, for the bench line after the lock */
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const int k = s_pool_ready ? slot_of(id) : -1;
    if (k >= 0) {
        const owner_t o = s_owner[k];
        bool handed = false;
        if (played && o.valid) {
            wyo_conn_t *c = s_conn[o.conn];
            if (c != NULL && c->active && c->gen == o.gen) {
                const ma_wyo_slot_t *sl = &s_pool.slot[k];
                c->played_stop_us = o.stop_us;
                c->played_audio_ms = sl->rate > 0 ? (uint32_t)((uint64_t)sl->samples * 1000u / sl->rate) : 0u;
                c->played_ingest_ms = (uint32_t)((o.stop_us - o.start_us) / 1000);
                __atomic_add_fetch(&c->played_pending, 1u, __ATOMIC_ACQ_REL); /* its task writes it */
                handed = true;
            }
        }
        if (!handed) {
            /* Not played (watchdog, failed feed, drop) or the connection that sent it is gone. */
            unsent = !played ? "not_played" : "no_connection";
        }
        ma_wyo_ingest_release(&s_pool, id);
        s_owner[k].valid = false;
    }
    xSemaphoreGive(s_lock);
    if (unsent != NULL) {
        ESP_LOGI(TAG, "MAWYO played=0 reason=%s", unsent);
    }
}
