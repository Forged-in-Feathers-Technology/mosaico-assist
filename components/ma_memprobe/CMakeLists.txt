idf_component_register(
    SRCS "ma_memprobe.c"
    INCLUDE_DIRS "include"
    PRIV_REQUIRES esp_timer freertos heap log
)
