# Link to Home Assistant: the persistent session (plan 02-08) and Test connection (plan 02-12).
# ma_ha_link_core.c and ma_ha_test_core.c are pure and host tested; ma_ha_link.c and
# ma_ha_link_test.c are the device glue. No idf_component.yml, so dependencies.lock stays honoured.
idf_component_register(
    SRCS "ma_ha_link_core.c" "ma_ha_link.c" "ma_ha_test_core.c" "ma_ha_link_test.c"
    INCLUDE_DIRS "include"
    REQUIRES ma_ha_proto
    PRIV_REQUIRES esp_websocket_client esp_http_client esp-tls mbedtls ma_ha_cfg wifi_manager
                  ma_memprobe cjson freertos heap esp_timer esp_hw_support log
)
