# Pure C Home Assistant wire contract (no IDF header). cJSON is a locked managed component;
# this component has no idf_component.yml so dependencies.lock stays honoured.
idf_component_register(
    SRCS "ma_ha_msg.c" "ma_ha_util.c"
    INCLUDE_DIRS "include"
    REQUIRES cjson
)
