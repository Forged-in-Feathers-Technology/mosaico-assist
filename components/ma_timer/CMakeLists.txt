# Pure C timer core (no IDF header, no clock of its own). Plan 04-14 adds the hub glue.
# No idf_component.yml, so dependencies.lock stays honoured.
idf_component_register(
    SRCS "ma_timer_core.c"
    INCLUDE_DIRS "include"
)
