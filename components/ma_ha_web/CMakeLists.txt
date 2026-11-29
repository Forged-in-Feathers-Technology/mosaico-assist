# GET and POST /api/ha and /api/ha/test. No idf_component.yml, so dependencies.lock stays honoured.
idf_component_register(
    SRCS "ma_ha_web.c" "ma_ha_web_json.c"
    INCLUDE_DIRS "include"
    REQUIRES esp_http_server ma_ha_cfg
    PRIV_REQUIRES ma_ha_proto ma_ha_link cjson log app_config heap
)
