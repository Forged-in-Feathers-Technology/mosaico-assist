# The cap_ha_tools group (RTR-05): the SAFE-02 gate and the tool-line describer (pure C plus cJSON,
# plan 03-05), the JSON-RPC client for /api/mcp/assist, the capability group and the entity
# snapshot (plan 03-06). No idf_component.yml, so dependencies.lock stays honoured.
idf_component_register(
    SRCS "ma_ha_tools_gate.c" "ma_ha_tools_line.c" "ma_ha_tools_snapshot.c" "ma_ha_mcp_client.c" "ma_ha_tools_cap.c"
    INCLUDE_DIRS "include"
    REQUIRES cjson app_claw
    PRIV_REQUIRES claw_cap esp_http_client esp-tls mbedtls ma_ha_cfg ma_ha_proto ma_memprobe
                  freertos heap esp_timer log
)
