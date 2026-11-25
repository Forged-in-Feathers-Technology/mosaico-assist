// SPDX-License-Identifier: Apache-2.0
/*
 * spike_base: Iris start, healthy rule, Wi-Fi from the board's NVS, RAM-only provisioning
 * and memory marks for the device spikes. See include/spike_base.h for the contract and
 * spike_prov.c for the parts that are tested on the host.
 *
 * Hard rules kept in this file (plan 01-20, threats T-01-44, T-01-45, T-01-67):
 *  - no NVS erase and no NVS write: the application partition is only read;
 *  - Wi-Fi credentials are read into the driver config and wiped, never logged;
 *  - the provisioning values are never logged, never stored in flash, never compiled in.
 */
#include "spike_base.h"

#include <inttypes.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>

#include "esp_event.h"
#include "esp_iris.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_ota_ops.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/task.h"
#include "iris_ota_support.h"
#include "lwip/sockets.h"
#include "ma_memprobe.h"
#include "nvs.h"
#include "nvs_flash.h"
#include "sdkconfig.h"

#define NAME_MAX_CHARS 15
#define LABEL_MAX_CHARS 31
#define USB_SETTLE_MS 2000
#define WIFI_RETRIES 5
#define PROV_MAX_ATTEMPTS 3
#define PROV_CLIENT_MS 10000
#define PROV_RECV_CHUNK 256
#define PROV_NONCE_REPRINT_US (20LL * 1000000LL)

#define BIT_GOT_IP BIT0
#define BIT_FAILED BIT1

static const char *TAG = "spike";
static char s_name[NAME_MAX_CHARS + 1] = "spike";
static bool s_started;

/* ------------------------------------------------------------------ names, logs, marks */

static void set_name(const char *name)
{
    size_t n = 0;
    for (; name != NULL && name[n] != '\0' && n < NAME_MAX_CHARS; ++n) {
        const char c = name[n];
        const bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
                        c == '_' || c == '-';
        s_name[n] = ok ? c : '_';
    }
    if (n > 0) {
        s_name[n] = '\0';
    }
}

void spike_log_step(const char *step, const char *fmt, ...)
{
    char text[160];
    text[0] = '\0';
    if (fmt != NULL && fmt[0] != '\0') {
        va_list ap;
        va_start(ap, fmt);
        vsnprintf(text, sizeof text, fmt, ap);
        va_end(ap);
    }
    ESP_LOGI(TAG, "SPIKE %s %s%s%s", s_name, step != NULL ? step : "step", text[0] != '\0' ? " " : "",
             text);
}

void spike_mark(const char *label)
{
    char full[LABEL_MAX_CHARS + 1];
    snprintf(full, sizeof full, "%s.%s", s_name, (label != NULL && label[0] != '\0') ? label : "mark");
    ma_mem_mark(full);
}

/* ------------------------------------------------------------------------------ healthy */

esp_err_t spike_mark_healthy(void)
{
    esp_ota_img_states_t state;
    if (esp_ota_get_state_partition(esp_ota_get_running_partition(), &state) == ESP_ERR_NOT_FOUND) {
        /* A native first install has blank otadata and no pending receipt. */
        return ESP_OK;
    }
    /* ESP-Iris accepts a pending image and reports HEALTHY to the host. */
    return esp_iris_mark_healthy();
}

esp_err_t spike_base_start(const char *name)
{
    if (s_started) {
        return ESP_ERR_INVALID_STATE;
    }
    s_started = true;
    set_name(name);
    /* The Wi-Fi driver names the network it joins at INFO level; keep that out of the log. */
    esp_log_level_set("wifi", ESP_LOG_WARN);
    spike_mark("boot");

    /* Count an early crash toward ESP-Iris crash-loop recovery: three resets in a row of the
     * same image restart into Vibe Mode by themselves. */
    ESP_ERROR_CHECK_WITHOUT_ABORT(esp_iris_boot_probe());

    /* The existing nvs partition is initialised, never erased. If it cannot be opened the
     * spike goes on without it (no Wi-Fi) and stays reachable and confirmed. */
    const esp_err_t nvs_err = nvs_flash_init();
    if (nvs_err != ESP_OK) {
        ESP_LOGE(TAG, "SPIKE %s nvs_init_failed err=%d (the partition is left as it is)", s_name,
                 (int)nvs_err);
    }

    iris_ota_support_start();
    vTaskDelay(pdMS_TO_TICKS(USB_SETTLE_MS));
    const esp_err_t healthy_err = spike_mark_healthy();
    spike_log_step("healthy", "err=%d", (int)healthy_err);
    spike_mark("healthy");
    ma_mem_replay();
    return nvs_err;
}

/* ------------------------------------------------------------------------------- Wi-Fi */

static EventGroupHandle_t s_wifi_events;
static bool s_wifi_inited;
static int s_wifi_retries;
static char s_ip[16];

static void on_wifi_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    (void)arg;
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        const wifi_event_sta_disconnected_t *d = data;
        if (s_wifi_retries < WIFI_RETRIES) {
            s_wifi_retries++;
            esp_wifi_connect();
        } else {
            /* the reason code is a number; the event also carries the SSID, which is not read */
            ESP_LOGW(TAG, "SPIKE %s wifi gave_up reason=%d", s_name, d != NULL ? (int)d->reason : -1);
            xEventGroupSetBits(s_wifi_events, BIT_FAILED);
        }
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        const ip_event_got_ip_t *ev = data;
        snprintf(s_ip, sizeof s_ip, IPSTR, IP2STR(&ev->ip_info.ip));
        s_wifi_retries = 0;
        xEventGroupSetBits(s_wifi_events, BIT_GOT_IP);
    }
}

/* Read the station credentials straight into the driver config. */
static esp_err_t read_wifi_credentials(wifi_config_t *cfg)
{
    nvs_handle_t handle;
    esp_err_t err = nvs_open("app", NVS_READONLY, &handle);
    if (err == ESP_ERR_NVS_NOT_FOUND) {
        return ESP_ERR_NOT_FOUND;
    }
    if (err != ESP_OK) {
        return err;
    }
    size_t len = sizeof cfg->sta.ssid;
    err = nvs_get_str(handle, "wifi_ssid", (char *)cfg->sta.ssid, &len);
    if (err == ESP_ERR_NVS_NOT_FOUND || (err == ESP_OK && cfg->sta.ssid[0] == '\0')) {
        err = ESP_ERR_NOT_FOUND;
    }
    if (err == ESP_OK) {
        len = sizeof cfg->sta.password;
        err = nvs_get_str(handle, "wifi_password", (char *)cfg->sta.password, &len);
        if (err == ESP_ERR_NVS_NOT_FOUND) {
            err = ESP_OK; /* an open network */
        }
    }
    nvs_close(handle);
    return err;
}

esp_err_t spike_wifi_start(void)
{
    if (!s_wifi_inited) {
        wifi_config_t cfg;
        memset(&cfg, 0, sizeof cfg);
        esp_err_t err = read_wifi_credentials(&cfg);
        if (err != ESP_OK) {
            spike_zero(&cfg, sizeof cfg);
            spike_log_step("wifi", "no_credentials err=%d", (int)err);
            return err;
        }
        if (cfg.sta.password[0] != '\0') {
            cfg.sta.threshold.authmode = WIFI_AUTH_WPA2_PSK; /* never fall back to an open AP */
        } else {
            cfg.sta.threshold.authmode = WIFI_AUTH_OPEN;
        }

        s_wifi_events = xEventGroupCreate();
        if (s_wifi_events == NULL) {
            spike_zero(&cfg, sizeof cfg);
            return ESP_ERR_NO_MEM;
        }
        spike_mark("wifi.pre");
        ESP_ERROR_CHECK(esp_netif_init());
        err = esp_event_loop_create_default();
        if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) {
            spike_zero(&cfg, sizeof cfg);
            return err;
        }
        esp_netif_create_default_wifi_sta();
        wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
        ESP_ERROR_CHECK(esp_wifi_init(&init));
        /* The driver keeps its settings in RAM: nothing is written to the nvs partition. */
        ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
        ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_wifi_event, NULL));
        ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, on_wifi_event, NULL));
        ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
        err = esp_wifi_set_config(WIFI_IF_STA, &cfg);
        spike_zero(&cfg, sizeof cfg); /* the driver has its own copy now */
        ESP_ERROR_CHECK(err);
        ESP_ERROR_CHECK(esp_wifi_start());
        s_wifi_inited = true;
    }

    const EventBits_t bits = xEventGroupWaitBits(s_wifi_events, BIT_GOT_IP | BIT_FAILED, pdFALSE, pdFALSE,
                                                 pdMS_TO_TICKS(CONFIG_SPIKE_WIFI_TIMEOUT_S * 1000));
    if (bits & BIT_GOT_IP) {
        wifi_ap_record_t ap;
        int rssi = 0;
        if (esp_wifi_sta_get_ap_info(&ap) == ESP_OK) {
            rssi = ap.rssi;
        }
        spike_zero(&ap, sizeof ap); /* it holds the SSID; only the RSSI was wanted */
        spike_mark("wifi.post");
        spike_log_step("wifi", "connected rssi=%d ip=%s", rssi, s_ip);
        return ESP_OK;
    }
    spike_log_step("wifi", "not_connected %s", (bits & BIT_FAILED) ? "gave_up" : "timeout");
    return ESP_ERR_TIMEOUT;
}

/* --------------------------------------------------------------------- provisioning */

static bool s_prov_used;

static int64_t now_us(void)
{
    return esp_timer_get_time();
}

/* One client: read one line, parse, answer OK or ERR. Returns the parser's status. */
static spike_prov_status_t serve_client(int fd, char *line_buf, const char *nonce, spike_config_t *out)
{
    spike_line_t line = {.buf = line_buf, .cap = SPIKE_PROV_LINE_MAX, .len = 0};
    spike_line_status_t st = SPIKE_LINE_MORE;
    char chunk[PROV_RECV_CHUNK];
    const struct timeval tv = {.tv_sec = 2, .tv_usec = 0};
    const int64_t give_up = now_us() + (int64_t)PROV_CLIENT_MS * 1000;

    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    while (st == SPIKE_LINE_MORE && now_us() < give_up) {
        const int got = recv(fd, chunk, sizeof chunk, 0);
        if (got <= 0) {
            break; /* closed, timed out or failed: the line is not complete */
        }
        size_t used = 0;
        st = spike_line_feed(&line, chunk, (size_t)got, &used);
    }
    spike_zero(chunk, sizeof chunk);

    spike_prov_status_t result = SPIKE_PROV_E_SYNTAX;
    if (st == SPIKE_LINE_DONE) {
        result = spike_prov_parse(line.buf, line.len, nonce, out);
    }
    spike_zero(line_buf, SPIKE_PROV_LINE_MAX);
    const char *reply = result == SPIKE_PROV_OK ? "OK\n" : "ERR\n";
    (void)send(fd, reply, strlen(reply), 0);
    return result;
}

static int open_listener(void)
{
    const int fd = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (fd < 0) {
        return -1;
    }
    const int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof addr);
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    addr.sin_port = htons(SPIKE_PROV_PORT);
    if (bind(fd, (struct sockaddr *)&addr, sizeof addr) != 0 || listen(fd, 1) != 0) {
        close(fd);
        return -1;
    }
    return fd;
}

esp_err_t spike_wait_config(spike_config_t *out)
{
    if (out == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    spike_zero(out, sizeof *out);
    if (s_prov_used) {
        return ESP_ERR_INVALID_STATE; /* one configuration per boot */
    }
    if (s_wifi_events == NULL || !(xEventGroupGetBits(s_wifi_events) & BIT_GOT_IP)) {
        return ESP_ERR_INVALID_STATE;
    }
    s_prov_used = true;

    char nonce[SPIKE_NONCE_LEN + 1];
    bool have_nonce = false;
    for (int i = 0; i < 8 && !have_nonce; ++i) {
        have_nonce = spike_nonce_from_random(esp_random(), nonce);
    }
    char *line_buf = malloc(SPIKE_PROV_LINE_MAX);
    const int listener = have_nonce && line_buf != NULL ? open_listener() : -1;
    if (listener < 0) {
        spike_zero(nonce, sizeof nonce);
        free(line_buf);
        spike_log_step("config", "listener_failed");
        return ESP_FAIL;
    }

    const int64_t deadline = now_us() + (int64_t)CONFIG_SPIKE_PROV_WINDOW_S * 1000000LL;
    int64_t next_print = 0;
    int attempts = 0;
    bool done = false;
    while (!done && attempts < PROV_MAX_ATTEMPTS && now_us() < deadline) {
        if (now_us() >= next_print) {
            /* The nonce is the one value printed on purpose: it is what the person at the
             * console reads to the host. It is short-lived and single-use. */
            spike_log_step("nonce", "%s port=%d seconds_left=%d", nonce, SPIKE_PROV_PORT,
                           (int)((deadline - now_us()) / 1000000LL));
            next_print = now_us() + PROV_NONCE_REPRINT_US;
        }
        fd_set readable;
        FD_ZERO(&readable);
        FD_SET(listener, &readable);
        struct timeval tv = {.tv_sec = 1, .tv_usec = 0};
        if (select(listener + 1, &readable, NULL, NULL, &tv) <= 0) {
            continue;
        }
        const int client = accept(listener, NULL, NULL);
        if (client < 0) {
            continue;
        }
        attempts++;
        const spike_prov_status_t st = serve_client(client, line_buf, nonce, out);
        shutdown(client, SHUT_RDWR);
        close(client);
        if (st == SPIKE_PROV_OK) {
            done = true;
        } else {
            spike_log_step("config", "refused status=%d attempt=%d", (int)st, attempts);
        }
    }
    close(listener);
    spike_zero(nonce, sizeof nonce);
    free(line_buf);

    if (!done) {
        spike_zero(out, sizeof *out);
        spike_log_step("config", "none attempts=%d", attempts);
        return attempts >= PROV_MAX_ATTEMPTS ? ESP_FAIL : ESP_ERR_TIMEOUT;
    }
    /* Which fields arrived, never what they hold. */
    spike_log_step("config", "received http=%d https=%d token=%d ca=%d helper=%d", out->url_http[0] != '\0',
                   out->url_https[0] != '\0', out->token[0] != '\0', out->ca_pem[0] != '\0',
                   out->helper_name[0] != '\0');
    return ESP_OK;
}
