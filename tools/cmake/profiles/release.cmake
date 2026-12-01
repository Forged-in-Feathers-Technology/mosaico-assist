# Release build profile: lets a tagged build pass -DPROJECT_VER (REL-02, plan 05-01).
#
#   tools/host/docker_build.sh LABEL -- -DESP_MOSAICO_BUILD_PROFILE=tools/cmake/profiles/release.cmake \
#                                       -DPROJECT_VER=1.0.0-rc.1
#
# Why a profile and not a bare -DPROJECT_VER: with ANY -D option on its command line, idf.py runs
# CMake once BEFORE it loads the board manager extension, so SDKCONFIG_DEFAULTS is still empty in
# that first run and the build configures target esp32 and stops at mosaico_module_camera (the
# same behaviour spikes/02-ui-stack/profile.cmake documents; measured again by plan 05-01 with a
# bare -DPROJECT_VER). This profile rebuilds the list the extension injects later, in the same
# order (sdkconfig.defaults, then board_manager.defaults), and changes nothing else: it adds no
# sdkconfig file, so the resolved configuration and dependencies.lock are those of an unprofiled
# build. When the extension already set the list (cache entry or environment) it is used as is.
#
# PROJECT_VER is required and must be a release version (vX.Y.Z without the v, or X.Y.Z-rc.N),
# so a profile build can never carry a free-form string into esp_app_desc, project_description.json,
# build-manifest.json and the .irisfw release. project(VERSION ...) is not touched: it rejects -rc.N.
if(NOT PROJECT_VER MATCHES "^[0-9]+\\.[0-9]+\\.[0-9]+(-rc\\.[0-9]+)?$")
    message(FATAL_ERROR "release profile: PROJECT_VER must be X.Y.Z or X.Y.Z-rc.N, got '${PROJECT_VER}'")
endif()
if(SDKCONFIG_DEFAULTS)
    set(_ma_release_base "${SDKCONFIG_DEFAULTS}")
elseif(NOT "$ENV{SDKCONFIG_DEFAULTS}" STREQUAL "")
    set(_ma_release_base "$ENV{SDKCONFIG_DEFAULTS}")
else()
    set(_ma_release_base
        "${CMAKE_SOURCE_DIR}/sdkconfig.defaults;${CMAKE_SOURCE_DIR}/components/gen_bmgr_codes/board_manager.defaults")
endif()
if(NOT _ma_release_base MATCHES "board_manager\\.defaults"
        OR NOT EXISTS "${CMAKE_SOURCE_DIR}/components/gen_bmgr_codes/board_manager.defaults")
    message(FATAL_ERROR "release profile: the board defaults are missing (SDKCONFIG_DEFAULTS "
        "'${_ma_release_base}'); run `idf.py bmgr -c ./boards -b esp_mosaico` first. Not building a "
        "variant that would silently fall back to another target.")
endif()
set(SDKCONFIG_DEFAULTS "${_ma_release_base}")
message(STATUS "[release profile] PROJECT_VER = ${PROJECT_VER}")
