idf_component_register(
    SRCS "spike_base.c" "spike_prov.c"
    INCLUDE_DIRS "include"
    REQUIRES esp_common
    PRIV_REQUIRES esp_iris esp_mosaico_app_recovery ma_memprobe app_update nvs_flash
                  esp_wifi esp_netif esp_event esp_timer esp_hw_support lwip log freertos
)
