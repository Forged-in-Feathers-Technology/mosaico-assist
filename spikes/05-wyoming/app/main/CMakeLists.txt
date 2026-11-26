idf_component_register(SRCS "main.c" "wyoming_server.c" "wyoming_proto.c"
    INCLUDE_DIRS "."
    PRIV_REQUIRES spike_base mdns lwip esp_timer esp_system freertos log)
