# No idf_component.yml, so dependencies.lock stays honoured. Dependencies are named in REQUIRES only.
idf_component_register(
    SRCS "ma_face.c" "ma_face_anim.c" "ma_face_icons.c" "ma_face_strip.c" "ma_face_baseline.c" "ma_face_model.c" "ma_face_homie.c" "ma_face_overlay.c" "ma_face_screen.c"
    INCLUDE_DIRS "include"
    REQUIRES display_service lvgl ma_screen
    PRIV_REQUIRES ma_memprobe esp_timer log freertos wifi_manager
)
