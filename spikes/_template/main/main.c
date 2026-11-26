// SPDX-License-Identifier: Apache-2.0
/*
 * The template spike app (plan 01-20). A real spike copies this directory and replaces the
 * body of app_main after spike_base_start().
 *
 * What it shows: Iris up and the image confirmed (spike_base_start ends with
 * spike_mark_healthy(), which wraps esp_iris_mark_healthy()), memory marks, Wi-Fi from the
 * board's own NVS, one provisioning window, and a heartbeat. It never erases or writes the
 * application NVS partition and logs no SSID, password or provisioned value.
 */
#include <inttypes.h>

#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "sdkconfig.h"
#include "spike_base.h"

#define HEARTBEAT_MS 30000

static const char *TAG = "spike";

void app_main(void)
{
    spike_base_start("template");
    ESP_LOGI(TAG, "SPIKE template ready");

#if CONFIG_SPIKE_TEMPLATE_PROVISION_DEMO
    if (spike_wifi_start() == ESP_OK) {
        static spike_config_t cfg; /* RAM only, in BSS, never flash */
        if (spike_wait_config(&cfg) == ESP_OK) {
            /* a real spike uses cfg here */
            spike_log_step("demo", "config accepted");
        }
        spike_zero(&cfg, sizeof cfg);
    }
#endif

    for (uint32_t beat = 1;; ++beat) {
        vTaskDelay(pdMS_TO_TICKS(HEARTBEAT_MS));
        spike_log_step("heartbeat", "n=%" PRIu32 " up_ms=%" PRId64, beat, esp_timer_get_time() / 1000);
        spike_mark("hb");
    }
}
