# Pure C tone synthesis (no IDF header; newlib's libm is linked by default).
# No idf_component.yml, so dependencies.lock stays honoured.
idf_component_register(
    SRCS "ma_tone.c"
    INCLUDE_DIRS "include"
)
