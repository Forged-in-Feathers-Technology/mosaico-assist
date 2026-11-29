/*
 * Phase 3 plan 03-10 (SAFE-01, D-17): WeChat is compiled out of the product, but the vendor
 * Mosaic UI (GSP) stays on, and main.c still creates this service under ESP_ERROR_CHECK. This
 * stub is built instead of wechat_binding_service.c when CONFIG_APP_CLAW_CAP_IM_WECHAT is off.
 * It never touches the network and never holds a credential: every start is refused, the status
 * stays idle and unconfigured.
 */
#include "wechat_binding_service.h"

#include <string.h>

struct wechat_binding_service_t {
    int unused;
};

static struct wechat_binding_service_t s_stub;

esp_err_t wechat_binding_service_create(
    const wechat_binding_service_config_t *config,
    wechat_binding_service_handle_t *ret_handle)
{
    (void)config;
    if (ret_handle == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    *ret_handle = &s_stub;
    return ESP_OK;
}

void wechat_binding_service_delete(wechat_binding_service_handle_t handle)
{
    (void)handle;
}

esp_err_t wechat_binding_service_start(
    wechat_binding_service_handle_t handle,
    const char *account_id,
    bool force,
    wechat_binding_persist_mode_t persist_mode)
{
    (void)handle;
    (void)account_id;
    (void)force;
    (void)persist_mode;
    return ESP_ERR_NOT_SUPPORTED;
}

esp_err_t wechat_binding_service_cancel(wechat_binding_service_handle_t handle)
{
    (void)handle;
    return ESP_OK;
}

esp_err_t wechat_binding_service_get_status(
    wechat_binding_service_handle_t handle,
    wechat_binding_status_t *ret_status)
{
    (void)handle;
    if (ret_status == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    memset(ret_status, 0, sizeof(*ret_status));
    ret_status->state = WECHAT_BINDING_STATE_IDLE;
    return ESP_OK;
}

esp_err_t wechat_binding_service_get_session(
    wechat_binding_service_handle_t handle,
    wechat_binding_session_t *ret_session)
{
    (void)handle;
    if (ret_session == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    memset(ret_session, 0, sizeof(*ret_session));
    return ESP_OK;
}

esp_err_t wechat_binding_service_register_cb(
    wechat_binding_service_handle_t handle,
    wechat_binding_event_cb_t callback,
    void *user_ctx)
{
    (void)handle;
    (void)callback;
    (void)user_ctx;
    return ESP_OK;
}

esp_err_t wechat_binding_service_unregister_cb(
    wechat_binding_service_handle_t handle,
    wechat_binding_event_cb_t callback,
    void *user_ctx)
{
    (void)handle;
    (void)callback;
    (void)user_ctx;
    return ESP_OK;
}
