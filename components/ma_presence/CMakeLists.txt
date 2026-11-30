# ma_presence: the pure presence decision core (ma_presence_core.c, host tested, no IDF header) and, with
# CONFIG_MA_PRESENCE_ENABLE, the camera and face detection glue (ma_presence.cpp, plan 04-19).
# The camera side feeds the core ONE boolean per pass. Privacy source rule (check_no_camera_egress.py --source):
# no network component and no ma_ha_ component or header here; main.c hands over plain settings.
# human_face_detect (with esp-dl and dl_fft) is declared in main/idf_component.yml, so dependencies.lock holds it.
if(CONFIG_MA_PRESENCE_ENABLE)
    idf_component_register(
        SRCS "ma_presence_core.c" "ma_presence.cpp"
        INCLUDE_DIRS "include"
        REQUIRES esp_common
        PRIV_REQUIRES mosaico_camera_service ma_memprobe espressif__human_face_detect esp_timer freertos log
    )
else()
    idf_component_register(
        SRCS "ma_presence_core.c"
        INCLUDE_DIRS "include"
        REQUIRES esp_common
    )
endif()
