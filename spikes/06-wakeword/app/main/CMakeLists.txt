idf_component_register(SRCS "main.c"
    INCLUDE_DIRS "."
    PRIV_REQUIRES spike_base esp_timer esp_system freertos log
                  espressif__esp-sr joltwallet__littlefs esp-mosaico-bsp espressif__esp_codec_dev)
