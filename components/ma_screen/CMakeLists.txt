# Pure C screen policy (no IDF header, no clock of its own): the screen arbiter (D-17), the sleep
# stages (D-18) and the agent screen spec validator (D-11). Plan 04-14 adds the hub glue.
# No idf_component.yml, so dependencies.lock stays honoured. `cjson` is the locked managed cJSON component (IDF 6.2 has no `json`).
idf_component_register(
    SRCS "ma_screen_arbiter.c" "ma_screen_power.c" "ma_screen_spec.c"
    INCLUDE_DIRS "include"
    REQUIRES cjson
)
