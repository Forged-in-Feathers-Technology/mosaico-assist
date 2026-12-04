# Bench build profile (D-15, plan 05-05): turns the bench diagnostics back on.
#
#   tools/host/docker_build.sh LABEL --profile tools/cmake/profiles/bench.cmake
#
# Release builds ship without soak marks and touch tracing. Those symbols depend on
# CONFIG_MA_BENCH_BUILD, which only this profile turns on (through sdkconfig.bench). The profile
# changes nothing else: the same base list as release.cmake (sdkconfig.defaults, then the board
# defaults), plus sdkconfig.bench. tools/ci/check_sdkconfig_safe.py judges the result `"bench":
# true` and a release build without the profile `"bench": false`.
#
# Why the base list is rebuilt here: docker_build.sh passes the profile as a -D option, and with ANY
# -D option idf.py runs CMake once before the board manager extension injects the defaults (see
# release.cmake). An already set SDKCONFIG_DEFAULTS (cache entry or environment) is used as is,
# with sdkconfig.bench appended.
if(SDKCONFIG_DEFAULTS)
    set(_ma_bench_base "${SDKCONFIG_DEFAULTS}")
elseif(NOT "$ENV{SDKCONFIG_DEFAULTS}" STREQUAL "")
    set(_ma_bench_base "$ENV{SDKCONFIG_DEFAULTS}")
else()
    set(_ma_bench_base
        "${CMAKE_SOURCE_DIR}/sdkconfig.defaults;${CMAKE_SOURCE_DIR}/components/gen_bmgr_codes/board_manager.defaults")
endif()
if(NOT _ma_bench_base MATCHES "board_manager\\.defaults"
        OR NOT EXISTS "${CMAKE_SOURCE_DIR}/components/gen_bmgr_codes/board_manager.defaults")
    message(FATAL_ERROR "bench profile: the board defaults are missing (SDKCONFIG_DEFAULTS "
        "'${_ma_bench_base}'); run `idf.py bmgr -c ./boards -b esp_mosaico` first. Not building a "
        "variant that would silently fall back to another target.")
endif()
set(SDKCONFIG_DEFAULTS "${_ma_bench_base};${CMAKE_SOURCE_DIR}/tools/cmake/profiles/sdkconfig.bench")
message(STATUS "[bench profile] bench diagnostics on: ${CMAKE_SOURCE_DIR}/tools/cmake/profiles/sdkconfig.bench")
