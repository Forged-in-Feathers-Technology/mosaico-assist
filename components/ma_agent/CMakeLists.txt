# The voice channel into the ESP-Claw root agent (RTR-03): a pure request/drain/policy core
# (ma_agent_core.c, host tested, no IDF header) and the IDF glue (ma_agent.c: worker task,
# claw_agent_mgr calls, authorizer, context hook, tool observer; plan 03-07).
# No idf_component.yml, so dependencies.lock stays honoured.
idf_component_register(
    SRCS "ma_agent_core.c" "ma_agent.c" "ma_agent_screen_cap.c"
    INCLUDE_DIRS "include"
    REQUIRES ma_ha_tools app_claw ma_screen ma_face cjson
    PRIV_REQUIRES app_config claw_manager claw_core claw_cap
                  freertos heap esp_timer log
)
