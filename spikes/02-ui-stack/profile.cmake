# Build profile of the 02-ui-stack spike (FND-04): LVGL without GSP.
# Loaded by the root CMakeLists.txt through ESP_MOSAICO_BUILD_PROFILE, before
# flash_partition_defaults.cmake. It appends spikes/02-ui-stack/sdkconfig.gsp-off to
# SDKCONFIG_DEFAULTS, after the defaults the board manager owns, and edits no other file.
#
# Why it rebuilds the list itself when it is empty: with any -D option on its command line
# (the profile is one), idf.py runs CMake once BEFORE it loads the board manager extension,
# so SDKCONFIG_DEFAULTS is still empty in that first run (measured in plans 01-12 and 01-23:
# without this the first run configures target esp32 and stops at mosaico_module_camera).
# The list built here is the one the extension injects later, in the same order:
# sdkconfig.defaults, then board_manager.defaults. When the extension has already set it
# (environment variable or cache entry) that value is used as it is.
# flash_partition_defaults.cmake prefers a CMake variable over the environment variable, so the
# environment value is carried over into the variable here.
if(SDKCONFIG_DEFAULTS)
    set(_ma_ui_stack_base "${SDKCONFIG_DEFAULTS}")
elseif(NOT "$ENV{SDKCONFIG_DEFAULTS}" STREQUAL "")
    set(_ma_ui_stack_base "$ENV{SDKCONFIG_DEFAULTS}")
else()
    set(_ma_ui_stack_base
        "${CMAKE_SOURCE_DIR}/sdkconfig.defaults;${CMAKE_SOURCE_DIR}/components/gen_bmgr_codes/board_manager.defaults")
endif()
if(NOT _ma_ui_stack_base MATCHES "board_manager\\.defaults"
        OR NOT EXISTS "${CMAKE_SOURCE_DIR}/components/gen_bmgr_codes/board_manager.defaults")
    message(FATAL_ERROR "ui-stack profile: the board defaults are missing (SDKCONFIG_DEFAULTS "
        "'${_ma_ui_stack_base}'); run `idf.py bmgr -c ./boards -b esp_mosaico` first. Not building a "
        "variant that would silently fall back to another target.")
endif()
# profile-native.cmake sets this to sdkconfig.gsp-off-system-ui-off before including this file.
if(NOT _ma_ui_stack_overrides)
    set(_ma_ui_stack_overrides "${CMAKE_CURRENT_LIST_DIR}/sdkconfig.gsp-off")
endif()
set(SDKCONFIG_DEFAULTS "${_ma_ui_stack_base};${_ma_ui_stack_overrides}")
message(STATUS "[ui-stack spike] SDKCONFIG_DEFAULTS = ${SDKCONFIG_DEFAULTS}")
