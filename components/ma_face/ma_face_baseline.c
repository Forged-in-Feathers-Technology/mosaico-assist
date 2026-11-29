/*
 * Stub baseline producer (D-07, Research Pattern 4).
 *
 * display_service_open() only works when s_display.presenter != NULL, and that is set
 * only by display_service_presenter_start_baseline(). With mosaic_ui_start() skipped
 * nothing calls it, so we do, with a producer that renders nothing: quiesce and
 * activate succeed at once. The exclusive LVGL session takes the presenter over from it.
 */
#include "sdkconfig.h"

#include "esp_check.h"
#include "esp_log.h"

#include "display_service.h"

#include "ma_face_internal.h"

#if CONFIG_MA_FACE_SKIP_VENDOR_UI

static const char *TAG = "ma_face_base";

static const char s_identity = 'f';

static esp_err_t stub_quiesce(void *ctx, uint32_t timeout_ms)
{
    (void)ctx;
    (void)timeout_ms;
    return ESP_OK;
}

static esp_err_t stub_activate(void *ctx, esp_display_presenter_t *presenter,
                               uint32_t generation)
{
    (void)ctx;
    (void)presenter;
    (void)generation;
    return ESP_OK;
}

static const display_service_present_producer_ops_t s_ops = {
    .quiesce = stub_quiesce,
    .activate = stub_activate,
};

esp_err_t ma_face_baseline_start(void)
{
    esp_display_presenter_t *presenter = NULL;
    esp_lcd_touch_handle_t touch = NULL;
    uint32_t generation = 0;
    const display_service_present_producer_t producer = {
        .identity = &s_identity,
        .ops = &s_ops,
        .ctx = NULL,
    };
    esp_err_t err = display_service_presenter_start_baseline(
        &producer, &presenter, &touch, &generation);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "start stub baseline failed: %s", esp_err_to_name(err));
    }
    return err;
}

#else

esp_err_t ma_face_baseline_start(void)
{
    /* D-08: the vendor loader already owns a baseline producer. */
    return ESP_OK;
}

#endif
