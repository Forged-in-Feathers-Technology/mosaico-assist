// SPDX-License-Identifier: Apache-2.0
/*
 * Iris-enabled spike skeleton, first slice (plan 01-20, task 1).
 *
 * What it proves: the app boots from main_app, ESP-Iris is up (log, status, software entry
 * to Vibe Mode), the image is confirmed so the bootloader does not roll it back, and the
 * heap marks print. It never erases or writes the application NVS partition.
 */
#include <inttypes.h>
#include <stdbool.h>

#include "esp_err.h"
#include "esp_iris.h"
#include "esp_log.h"
#include "esp_ota_ops.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "iris_ota_support.h"
#include "ma_memprobe.h"
#include "nvs_flash.h"

#define HEARTBEAT_MS 30000

static const char *TAG = "spike";

/* The rule of main/app_recovery.c: a native first install has blank otadata and no
 * pending receipt, so there is nothing to confirm; otherwise ESP-Iris accepts the pending
 * image and reports HEALTHY to the host. */
static esp_err_t mark_healthy(void)
{
    esp_ota_img_states_t state;
    if (esp_ota_get_state_partition(esp_ota_get_running_partition(), &state) == ESP_ERR_NOT_FOUND) {
        return ESP_OK;
    }
    return esp_iris_mark_healthy();
}

void app_main(void)
{
    ma_mem_mark("template.boot");
    /* Count an early crash toward ESP-Iris crash-loop recovery (three resets in a row of the
     * same image select Vibe Mode by themselves). */
    ESP_ERROR_CHECK_WITHOUT_ABORT(esp_iris_boot_probe());

    /* The existing nvs partition is initialised, never erased: if it cannot be opened the
     * spike reports it and carries on without it. */
    const esp_err_t nvs_err = nvs_flash_init();
    if (nvs_err != ESP_OK) {
        ESP_LOGE(TAG, "SPIKE template nvs_init_failed err=%d (not erased)", (int)nvs_err);
    }

    iris_ota_support_start();
    vTaskDelay(pdMS_TO_TICKS(2000));
    const esp_err_t healthy_err = mark_healthy();
    ESP_LOGI(TAG, "SPIKE template healthy err=%d", (int)healthy_err);
    ma_mem_mark("template.healthy");
    ma_mem_replay();

    ESP_LOGI(TAG, "SPIKE template ready");

    for (uint32_t beat = 1;; ++beat) {
        vTaskDelay(pdMS_TO_TICKS(HEARTBEAT_MS));
        ESP_LOGI(TAG, "SPIKE template heartbeat n=%" PRIu32 " up_ms=%" PRId64, beat,
                 esp_timer_get_time() / 1000);
        ma_mem_mark("template.hb");
    }
}
