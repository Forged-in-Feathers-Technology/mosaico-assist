# ma_voice: the pure turn logic (ma_voice_core.c, ma_router.c, plus the reply helper; host tested, no IDF header) and the
# explicit voice-to-face map (pure, host tested) and the device shell (service task, audio path, HA sink, face glue; plan 02-10).
# No idf_component.yml, so dependencies.lock stays honoured.
idf_component_register(
    SRCS "ma_voice_core.c" "ma_router.c" "ma_reply.c" "ma_voice_map.c"
         "ma_voice_service.c" "ma_voice_audio.c" "ma_voice_sink_ha.c" "ma_voice_glue.c" "ma_voice_sat.c"
    INCLUDE_DIRS "include"
    REQUIRES ma_tone app_settings_service ma_timer ma_screen
    PRIV_REQUIRES ma_ha_proto ma_ha_link ma_ha_cfg ma_face ma_memprobe ma_agent ma_ha_tools
                  audio_hub audio_playback espressif__esp_audio_effects esp_board_manager gen_bmgr_codes
                  esp_timer esp_hw_support heap freertos log
)
