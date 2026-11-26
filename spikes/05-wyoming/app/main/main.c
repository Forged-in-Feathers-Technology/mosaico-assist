// SPDX-License-Identifier: Apache-2.0
/*
 * Spike S5, stage 2 (plan 01-14, FND-04): the board as a Wyoming satellite for Home Assistant.
 *
 * spike_base_start() brings Iris up and confirms the image; spike_wifi_start() joins the board's
 * own Wi-Fi from NVS; wyoming_server_start() opens TCP port 10700 and advertises `_wyoming._tcp`.
 * The provisioning listener of spike_base is not used: nothing is provisioned and nothing about the
 * test home is compiled in. No microphone is opened and no audio is kept.
 *
 * Log lines: `WYOSPIKE event=.. rx_type=.. ms=..`. Memory marks (`MAMEM`) are labelled
 * wyoming.<point>: wifi.pre, wifi.post, lis.pre, lis.post (before and after the listener and mDNS),
 * conn (the first connection), run (the first run-satellite) and hb (every 30 s).
 */
#include <inttypes.h>

#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "spike_base.h"
#include "wyoming_server.h"

#define HEARTBEAT_MS 30000

void app_main(void)
{
    spike_base_start("wyoming");
    spike_log_step("ready", "wyoming satellite spike");

    if (spike_wifi_start() == ESP_OK) {
        const esp_err_t err = wyoming_server_start();
        spike_log_step("server", "err=%d", (int)err);
    } else {
        spike_log_step("server", "not_started no_wifi");
    }

    for (uint32_t beat = 1;; ++beat) {
        vTaskDelay(pdMS_TO_TICKS(HEARTBEAT_MS));
        spike_log_step("heartbeat", "n=%" PRIu32 " up_ms=%" PRId64, beat, esp_timer_get_time() / 1000);
        wyoming_server_log_stats();
        spike_mark("hb");
    }
}
