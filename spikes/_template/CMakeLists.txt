# Iris-enabled skeleton for the device spikes (FND-04, D-12).
#
# A standalone project: built by `tools/host/docker_build.sh LABEL --project spikes/_template`
# (or a copy of this directory under spikes/), never part of the product build. Its image is
# installed into main_app only, through tools/board/guard.py. It does not build or write the
# bootloader, the partition table or otadata (the build still produces them; nobody flashes them).
cmake_minimum_required(VERSION 3.16)

get_filename_component(MA_ROOT "${CMAKE_CURRENT_LIST_DIR}/../.." ABSOLUTE)
set(MOSAICO_UTILS_ROOT "${MA_ROOT}/third-party/esp-mosaico-utils")

# The same ESP-IDF tree state as the product (the SPI2 patch and the small IDF fixes).
# esp_idf_patch.cmake finds the patch under CMAKE_SOURCE_DIR/tools, which here is this
# directory, so CMAKE_SOURCE_DIR names the repository root for the length of the include.
set(MA_SAVED_SOURCE_DIR "${CMAKE_SOURCE_DIR}")
set(CMAKE_SOURCE_DIR "${MA_ROOT}")
include("${MA_ROOT}/tools/cmake/esp_idf_patch.cmake")
set(CMAKE_SOURCE_DIR "${MA_SAVED_SOURCE_DIR}")

# The sdkconfig lives in the build directory, not in the source tree.
if(NOT SDKCONFIG)
    set(SDKCONFIG "${CMAKE_BINARY_DIR}/sdkconfig")
endif()
# The partition table is the root CSV (the retained layout), never a table of our own. The
# absolute path is written at configure time so the project can sit anywhere under the tree.
file(WRITE "${CMAKE_BINARY_DIR}/spike_partition.defaults"
    "CONFIG_PARTITION_TABLE_CUSTOM=y\n"
    "CONFIG_PARTITION_TABLE_CUSTOM_FILENAME=\"${MA_ROOT}/partitions_16MB.csv\"\n")
set(SDKCONFIG_DEFAULTS
    "${CMAKE_CURRENT_LIST_DIR}/sdkconfig.defaults;${CMAKE_BINARY_DIR}/spike_partition.defaults")

# Requirements are expanded before Kconfig: the same Iris profile as the product (USB only).
set(ESP_IRIS_BUILD_PROFILE "usb" CACHE STRING "ESP-Iris dependency profile" FORCE)
list(APPEND EXTRA_COMPONENT_DIRS
    "${MOSAICO_UTILS_ROOT}/ESP-Iris/components/esp_iris"
    "${MOSAICO_UTILS_ROOT}/esp-mosaico-vibe-mode/components/esp_mosaico_app_recovery"
    "${MOSAICO_UTILS_ROOT}/esp-mosaico-vibe-mode/components/esp_mosaico_boot"
    "${MA_ROOT}/components/ma_memprobe")
# components/spike_base next to this file is found by ESP-IDF without being listed.

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(spike_template VERSION 0.1.0)
