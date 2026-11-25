/* Host harness for components/ma_memprobe/ma_memprobe.c, compiled against ./stubs by
 * tools/ci/test_ma_memprobe_host.py. It plays boot: odd labels, adjacent marks with the
 * same label, more marks than the ring holds, the replay, a second replay call.
 *
 *   harness SCENARIO   with SCENARIO = early (clock at 3 s when the replay is asked for)
 *                      or late (clock at 12 s)
 * stdout is the device log; the replay delay and the critical-section state go to stderr. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "ma_memprobe.h"

struct ma_host_timer {
    esp_timer_create_args_t args;
    uint64_t timeout_us;
    int started;
};

static int64_t s_now_us;
static struct ma_host_timer s_timer;
static int s_creates;
int ma_host_critical_depth;

int64_t ma_host_now_us(void) { return s_now_us; }
int64_t esp_timer_get_time(void) { return s_now_us; }

esp_err_t esp_timer_create(const esp_timer_create_args_t *args, esp_timer_handle_t *out)
{
    s_creates++;
    s_timer.args = *args;
    *out = &s_timer;
    return ESP_OK;
}

esp_err_t esp_timer_start_once(esp_timer_handle_t timer, uint64_t timeout_us)
{
    timer->timeout_us = timeout_us;
    timer->started++;
    return ESP_OK;
}

int main(int argc, char **argv)
{
    int late = argc > 1 && strcmp(argv[1], "late") == 0;
    char long_label[80];
    char name[16];

    memset(long_label, 'x', sizeof(long_label) - 1);
    long_label[sizeof(long_label) - 1] = '\0';

    s_now_us = 100000;
    ma_mem_mark("boot");
    s_now_us += 1500;
    ma_mem_mark(NULL);
    ma_mem_mark("");
    ma_mem_mark("board.pre");
    ma_mem_mark("board.pre");                 /* adjacent, same label, same time */
    s_now_us += 2500;
    ma_mem_mark("we ird-label!");
    ma_mem_mark(long_label);
    ma_mem_mark("a\nMAMEM seq=9");            /* must not be able to forge a line */
    for (int i = 0; i < 50; i++) {            /* 58 marks in all: the 48-slot ring wraps */
        s_now_us += 1000;
        snprintf(name, sizeof(name), "m%d", i);
        ma_mem_mark(name);
    }
    s_now_us = late ? 12000000 : 3000000;
    ma_mem_replay();
    ma_mem_replay();                          /* only the first call counts */

    fprintf(stderr, "timer_creates=%d starts=%d delay_us=%llu critical_depth=%d\n", s_creates,
            s_timer.started, (unsigned long long)s_timer.timeout_us, ma_host_critical_depth);
    if (s_timer.started == 1) {
        s_now_us += (int64_t)s_timer.timeout_us;
        s_timer.args.callback(s_timer.args.arg);
    }
    fprintf(stderr, "critical_depth_after=%d\n", ma_host_critical_depth);
    return 0;
}
