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
#include "ma_memprobe.h"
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

static struct {
    uint32_t accepts, refused_peer, refused_full, conns, announces, timers, unknown;
} s_cnt;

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

static void op_event(void *ctx, const ma_wyo_evt_t *e)
{
    (void)ctx;
    if (e->kind == MA_WYO_EVT_RUN_SATELLITE) {
        s_run_seen = true;
    }
}

static void op_audio(void *ctx, const uint8_t *pcm, size_t bytes)
{
    (void)ctx;
    (void)pcm;
    (void)bytes;
}

static void conn_closed(wyo_conn_t *c)
{
    __atomic_add_fetch(&s_cnt.unknown, c->core.counters.unknown, __ATOMIC_RELAXED);
    xSemaphoreTake(s_lock, portMAX_DELAY);
    c->active = false;
    xSemaphoreGive(s_lock);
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

static bool s_mdns_ready, s_advertised;

static void mdns_up(void)
{
    if (s_mdns_ready) {
        return;
    }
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
    advertise(true);
    ma_mem_mark("wyo.lis.post");
    for (;;) {
        const int fd = accept(lfd, NULL, NULL);
        if (fd < 0) {
            if (errno != EAGAIN && errno != EWOULDBLOCK) {
                vTaskDelay(pdMS_TO_TICKS(200));
            }
            continue;
        }
        BUMP(s_cnt.accepts);
        if (ma_wyo_admit(live_count(), true) != MA_WYO_ADMIT_OK) {
            BUMP(s_cnt.refused_full);
            close(fd);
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
    if (!s_listening) {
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
    return snprintf(out, cap,
                    "MAWYO accepts=%" PRIu32 " refused_peer=%" PRIu32 " refused_full=%" PRIu32 " conns=%" PRIu32
                    " announces=%" PRIu32 " dropped_samples=%" PRIu32 " dropped_announcements=%" PRIu32
                    " timers=%" PRIu32 " unknown=%" PRIu32,
                    s_cnt.accepts, s_cnt.refused_peer, s_cnt.refused_full, s_cnt.conns, s_cnt.announces,
                    (uint32_t)0, (uint32_t)0, s_cnt.timers, s_cnt.unknown);
}
