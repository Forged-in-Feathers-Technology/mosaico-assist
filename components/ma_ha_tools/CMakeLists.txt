# SAFE-02 gate and tool-line describer: pure C plus cJSON. No idf_component.yml, so dependencies.lock
# stays honoured. Plan 03-06 adds the IDF-side files to SRCS.
idf_component_register(
    SRCS "ma_ha_tools_gate.c" "ma_ha_tools_line.c"
    INCLUDE_DIRS "include"
    REQUIRES cjson
)
