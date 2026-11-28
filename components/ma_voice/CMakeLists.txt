# Pure C turn logic (no IDF header). No idf_component.yml, so dependencies.lock stays honoured.
idf_component_register(
    SRCS "ma_voice_core.c" "ma_router.c"
    INCLUDE_DIRS "include"
    REQUIRES ma_tone
)
