# Build profile of the 02-ui-stack spike (FND-04): LVGL without GSP.
# Loaded by the root CMakeLists.txt through ESP_MOSAICO_BUILD_PROFILE, before
# flash_partition_defaults.cmake. It only appends spikes/02-ui-stack/sdkconfig.gsp-off to
# SDKCONFIG_DEFAULTS, after everything the board manager put there, and edits no other file.
#
# The board manager's idf.py extension puts sdkconfig.defaults and board_manager.defaults into
# the SDKCONFIG_DEFAULTS environment variable. flash_partition_defaults.cmake prefers a CMake
# variable over that environment variable, so this file carries the environment value over
# into the variable. If neither holds the board defaults the extension did not run (plan 01-12
# measured that the build then falls back to target esp32): stop instead of building that.
if(SDKCONFIG_DEFAULTS)
    set(_ma_ui_stack_base "${SDKCONFIG_DEFAULTS}")
else()
    set(_ma_ui_stack_base "$ENV{SDKCONFIG_DEFAULTS}")
endif()
if(NOT _ma_ui_stack_base MATCHES "board_manager\\.defaults")
    message(FATAL_ERROR "ui-stack profile: SDKCONFIG_DEFAULTS does not contain board_manager.defaults "
        "(got '${_ma_ui_stack_base}'). The board manager extension did not inject it; not building a "
        "variant that would silently fall back to another target.")
endif()
set(SDKCONFIG_DEFAULTS "${_ma_ui_stack_base};${CMAKE_CURRENT_LIST_DIR}/sdkconfig.gsp-off")
message(STATUS "[ui-stack spike] SDKCONFIG_DEFAULTS = ${SDKCONFIG_DEFAULTS}")
