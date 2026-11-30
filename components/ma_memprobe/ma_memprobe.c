/* ma_memprobe: see include/ma_memprobe.h. One log line per mark, parsed by tools/ci/parse_mem.py. */
#include "ma_memprobe.h"

#include <inttypes.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"

#define MA_MEM_RING_SIZE      48
#define MA_MEM_LABEL_SIZE     32          /* 31 characters and the terminator */
#define MA_MEM_REPLAY_AT_US   (10LL * 1000 * 1000)
#define MA_MEM_REPLAY_MIN_US  1000ULL

typedef struct {
    uint32_t seq;
    int64_t t_us;
    uint32_t int_free;
    uint32_t int_largest;
    uint32_t dma_free;
    uint32_t dma_largest;
    uint32_t psram_free;
    char label[MA_MEM_LABEL_SIZE];
} ma_mem_record_t;

static const char *TAG = "ma_memprobe";

static portMUX_TYPE s_lock = portMUX_INITIALIZER_UNLOCKED;
static ma_mem_record_t s_ring[MA_MEM_RING_SIZE];   /* the last 48 records, slot = seq % 48 */
static uint32_t s_next_seq;                        /* guarded by s_lock */
static bool s_replay_armed;                        /* guarded by s_lock */
static esp_timer_handle_t s_replay_timer;

static void copy_label(char *dst, const char *src)
{
    size_t n = 0;
    if (src != NULL) {
        for (; src[n] != '\0' && n < MA_MEM_LABEL_SIZE - 1; n++) {
            char c = src[n];
            bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
                      (c >= '0' && c <= '9') || c == '.' || c == '_';
            dst[n] = ok ? c : '_';
        }
    }
    if (n == 0) {
        static const char unnamed[] = "unnamed";
        for (; n < sizeof(unnamed) - 1; n++) {
            dst[n] = unnamed[n];
        }
    }
    dst[n] = '\0';
}

static void print_record(const ma_mem_record_t *r)
{
    ESP_LOGI(TAG,
             "MAMEM seq=%" PRIu32 " t_us=%" PRId64 " label=%s int_free=%" PRIu32
             " int_largest=%" PRIu32 " dma_free=%" PRIu32 " dma_largest=%" PRIu32
             " psram_free=%" PRIu32,
             r->seq, r->t_us, r->label, r->int_free, r->int_largest, r->dma_free,
             r->dma_largest, r->psram_free);
}

void ma_mem_mark(const char *label)
{
    ma_mem_record_t rec;

    copy_label(rec.label, label);
    /* The heap is read before the lock is taken: heap_caps_* take heap locks of their own. */
    rec.int_free = (uint32_t)heap_caps_get_free_size(MALLOC_CAP_INTERNAL);
    rec.int_largest = (uint32_t)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL);
    rec.dma_free = (uint32_t)heap_caps_get_free_size(MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL);
    rec.dma_largest = (uint32_t)heap_caps_get_largest_free_block(MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL);
    rec.psram_free = (uint32_t)heap_caps_get_free_size(MALLOC_CAP_SPIRAM);

    /* seq and t_us are taken together, so a higher seq never has an earlier time. */
    portENTER_CRITICAL(&s_lock);
    rec.seq = s_next_seq++;
    rec.t_us = esp_timer_get_time();
    s_ring[rec.seq % MA_MEM_RING_SIZE] = rec;
    portEXIT_CRITICAL(&s_lock);

    print_record(&rec);
}

static void replay_cb(void *arg)
{
    (void)arg;
    uint32_t end;
    portENTER_CRITICAL(&s_lock);
    end = s_next_seq;
    portEXIT_CRITICAL(&s_lock);

    uint32_t first = end > MA_MEM_RING_SIZE ? end - MA_MEM_RING_SIZE : 0;
    for (uint32_t seq = first; seq < end; seq++) {
        ma_mem_record_t rec;
        portENTER_CRITICAL(&s_lock);
        rec = s_ring[seq % MA_MEM_RING_SIZE];
        portEXIT_CRITICAL(&s_lock);
        if (rec.seq == seq) {      /* else a newer mark took the slot while we printed */
            print_record(&rec);
        }
    }
}

void ma_mem_replay(void)
{
    bool first;
    portENTER_CRITICAL(&s_lock);
    first = !s_replay_armed;
    s_replay_armed = true;
    portEXIT_CRITICAL(&s_lock);
    if (!first) {
        return;
    }

    const esp_timer_create_args_t args = {
        .callback = replay_cb,
        .arg = NULL,
        .dispatch_method = ESP_TIMER_TASK,
        .name = "ma_mem_replay",
        .skip_unhandled_events = false,
    };
    esp_err_t err = esp_timer_create(&args, &s_replay_timer);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "replay timer not created: %s", esp_err_to_name(err));
        return;
    }
    int64_t wait = MA_MEM_REPLAY_AT_US - esp_timer_get_time();
    uint64_t wait_us = wait > (int64_t)MA_MEM_REPLAY_MIN_US ? (uint64_t)wait : MA_MEM_REPLAY_MIN_US;
    err = esp_timer_start_once(s_replay_timer, wait_us);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "replay timer not started: %s", esp_err_to_name(err));
    }
}

#if defined(CONFIG_MA_SOAK_MARKS) && CONFIG_MA_SOAK_MARKS

#ifndef CONFIG_MA_SOAK_PERIOD_S
#define CONFIG_MA_SOAK_PERIOD_S 60
#endif

static esp_timer_handle_t s_soak_timer;
static uint32_t s_soak_n;                 /* touched only by the timer callback */
static char s_soak_label[16];             /* "soak." and up to ten digits */

static void soak_cb(void *arg)
{
    (void)arg;
    /* Built by hand: no printf family call, so the callback allocates nothing. */
    char digits[10];
    size_t d = 0;
    uint32_t n = s_soak_n++;
    do {
        digits[d++] = (char)('0' + n % 10);
        n /= 10;
    } while (n != 0 && d < sizeof(digits));
    size_t at = 0;
    for (const char *p = "soak."; *p != '\0'; p++) {
        s_soak_label[at++] = *p;
    }
    while (d > 0) {
        s_soak_label[at++] = digits[--d];
    }
    s_soak_label[at] = '\0';
    ma_mem_mark(s_soak_label);
}

void ma_mem_soak_start(void)
{
    if (s_soak_timer != NULL) {
        return;
    }
    const esp_timer_create_args_t args = {
        .callback = soak_cb,
        .arg = NULL,
        .dispatch_method = ESP_TIMER_TASK,
        .name = "ma_mem_soak",
        .skip_unhandled_events = true,
    };
    esp_timer_handle_t timer = NULL;
    esp_err_t err = esp_timer_create(&args, &timer);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "soak timer not created: %s", esp_err_to_name(err));
        return;
    }
    err = esp_timer_start_periodic(timer, (uint64_t)CONFIG_MA_SOAK_PERIOD_S * 1000000ULL);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "soak timer not started: %s", esp_err_to_name(err));
        esp_timer_delete(timer);
        return;
    }
    s_soak_timer = timer;
}

#else

void ma_mem_soak_start(void)
{
}

#endif
