# The Wyoming satellite: the pure core (parser, connection state machine, announcement pool, peer
# rules; no IDF header, host tested) and the socket and mDNS glue (ma_wyoming.c, plan 04-13).
# cJSON is the locked managed component, as for ma_ha_proto (IDF 6.2 has no `json` component).
# No idf_component.yml, so dependencies.lock stays honoured: mdns is already resolved through esp_iris.
idf_component_register(
    SRCS "ma_wyo_proto.c" "ma_wyo_conn.c" "ma_wyo_ingest.c" "ma_wyo_peer.c" "ma_wyoming.c"
    INCLUDE_DIRS "include"
    REQUIRES cjson
    PRIV_REQUIRES ma_ha_cfg ma_memprobe mdns lwip esp_netif esp_hw_support esp_timer heap freertos log
)
