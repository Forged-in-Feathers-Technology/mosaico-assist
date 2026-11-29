# Home Assistant settings in their own NVS namespace (D-16). No idf_component.yml, so
# dependencies.lock stays honoured; dependencies are named in REQUIRES only.
idf_component_register(
    SRCS "ma_ha_cfg.c" "ma_ha_cfg_core.c"
    INCLUDE_DIRS "include"
    REQUIRES esp_common
    PRIV_REQUIRES nvs_flash ma_ha_proto freertos log
)
