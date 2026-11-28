# Link to Home Assistant: Test connection (plan 02-12); plan 02-08 adds the persistent session.
# ma_ha_test_core.c is pure and host tested; ma_ha_link_test.c is the device glue. No
# idf_component.yml, so dependencies.lock stays honoured.
idf_component_register(
    SRCS "ma_ha_test_core.c" "ma_ha_link_test.c"
    INCLUDE_DIRS "include"
    REQUIRES ma_ha_proto
    PRIV_REQUIRES esp_websocket_client esp_http_client esp-tls mbedtls ma_ha_cfg
                  ma_memprobe cjson freertos heap esp_timer log
)
