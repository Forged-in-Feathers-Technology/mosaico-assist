# ma_presence: the pure presence decision core (ma_presence_core.c, host tested, no IDF header).
# Its only camera input is one boolean per sample; the camera and esp-dl glue arrives in plan 04-19.
# No idf_component.yml, so dependencies.lock stays honoured.
idf_component_register(
    SRCS "ma_presence_core.c"
    INCLUDE_DIRS "include"
)
