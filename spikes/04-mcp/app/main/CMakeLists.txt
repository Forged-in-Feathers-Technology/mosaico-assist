idf_component_register(SRCS "main.c" "mcp_policy.c"
    INCLUDE_DIRS "."
    PRIV_REQUIRES spike_base mcp-c-sdk cjson esp_http_client esp-tls mbedtls esp_timer
                  esp_system heap freertos log)
