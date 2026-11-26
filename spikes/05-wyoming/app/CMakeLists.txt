# Spike S5, stage 2 (plan 01-14, FND-04): Wyoming satellite registration from the board.
#
# A standalone project on the spikes/_template skeleton (D-12): built by
#   tools/host/docker_build.sh LABEL --project spikes/05-wyoming/app
# never part of the product build, installed into main_app only through tools/board/guard.py.
# The Iris profile, flash and memory settings are the template's sdkconfig.defaults, read from
# there (not copied); sdkconfig.defaults next to this file adds only what this spike needs.
cmake_minimum_required(VERSION 3.16)

get_filename_component(MA_ROOT "${CMAKE_CURRENT_LIST_DIR}/../../.." ABSOLUTE)
set(MA_TEMPLATE "${MA_ROOT}/spikes/_template")
set(MOSAICO_UTILS_ROOT "${MA_ROOT}/third-party/esp-mosaico-utils")

# The same ESP-IDF tree state as the product (the SPI2 patch and the small IDF fixes).
set(MA_SAVED_SOURCE_DIR "${CMAKE_SOURCE_DIR}")
set(CMAKE_SOURCE_DIR "${MA_ROOT}")
include("${MA_ROOT}/tools/cmake/esp_idf_patch.cmake")
set(CMAKE_SOURCE_DIR "${MA_SAVED_SOURCE_DIR}")

if(NOT SDKCONFIG)
    set(SDKCONFIG "${CMAKE_BINARY_DIR}/sdkconfig")
endif()
# The partition table is the root CSV (the retained layout), never a table of our own.
file(WRITE "${CMAKE_BINARY_DIR}/spike_partition.defaults"
    "CONFIG_PARTITION_TABLE_CUSTOM=y\n"
    "CONFIG_PARTITION_TABLE_CUSTOM_FILENAME=\"${MA_ROOT}/partitions_16MB.csv\"\n")
set(SDKCONFIG_DEFAULTS
    "${MA_TEMPLATE}/sdkconfig.defaults;${CMAKE_CURRENT_LIST_DIR}/sdkconfig.defaults;${CMAKE_BINARY_DIR}/spike_partition.defaults")

set(ESP_IRIS_BUILD_PROFILE "usb" CACHE STRING "ESP-Iris dependency profile" FORCE)
list(APPEND EXTRA_COMPONENT_DIRS
    "${MOSAICO_UTILS_ROOT}/ESP-Iris/components/esp_iris"
    "${MOSAICO_UTILS_ROOT}/esp-mosaico-vibe-mode/components/esp_mosaico_app_recovery"
    "${MOSAICO_UTILS_ROOT}/esp-mosaico-vibe-mode/components/esp_mosaico_boot"
    "${MA_ROOT}/components/ma_memprobe"
    "${MA_TEMPLATE}/components/spike_base")

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(spike_wyoming VERSION 0.1.0)
