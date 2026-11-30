# Pure C Wyoming satellite core (no IDF header): parser and connection state machine. Plan 04-13
# adds the socket and mDNS glue. cJSON is the locked managed component, as for ma_ha_proto.
idf_component_register(
    SRCS "ma_wyo_proto.c" "ma_wyo_conn.c" "ma_wyo_ingest.c" "ma_wyo_peer.c"
    INCLUDE_DIRS "include"
    REQUIRES cjson
)
