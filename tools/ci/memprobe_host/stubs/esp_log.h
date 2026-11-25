/* Host stand-in: ESP_LOGx prints the IDF line shape "I (<ms>) <tag>: <text>" to stdout. */
#pragma once
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>

typedef int esp_err_t;
#define ESP_OK 0
#define ESP_FAIL (-1)

int64_t ma_host_now_us(void);
static inline const char *esp_err_to_name(esp_err_t e) { return e == ESP_OK ? "ESP_OK" : "ESP_FAIL"; }

#define MA_HOST_LOG(level, tag, fmt, ...) \
    printf(level " (%" PRId64 ") %s: " fmt "\n", ma_host_now_us() / 1000, (tag), ##__VA_ARGS__)
#define ESP_LOGI(tag, fmt, ...) MA_HOST_LOG("I", tag, fmt, ##__VA_ARGS__)
#define ESP_LOGW(tag, fmt, ...) MA_HOST_LOG("W", tag, fmt, ##__VA_ARGS__)
