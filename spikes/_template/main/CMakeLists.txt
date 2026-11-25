idf_component_register(SRCS "main.c"
    PRIV_REQUIRES esp_iris esp_mosaico_app_recovery app_update ma_memprobe nvs_flash log esp_timer)
