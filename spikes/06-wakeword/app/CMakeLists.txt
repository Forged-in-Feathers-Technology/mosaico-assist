# Spike S6 (plan 01-15, FND-04): the wake-word bench app, two ESP-SR WakeNet models loaded by path.
#
# A standalone project on the spikes/_template skeleton (D-12): built by
#   tools/host/docker_build.sh LABEL --project spikes/06-wakeword/app [-- -DWAKE_VARIANT=mosaico|hiesp]
# never part of the product build. It is installed into main_app, and the models into the
# system partition (spikes/06-wakeword/scripts/make_system_image.py), only through tools/board/guard.py.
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
# The partition table is the root CSV (the retained layout), never a table of our own: it has
# no `model` partition, which is the point of this spike.
file(WRITE "${CMAKE_BINARY_DIR}/spike_partition.defaults"
    "CONFIG_PARTITION_TABLE_CUSTOM=y\n"
    "CONFIG_PARTITION_TABLE_CUSTOM_FILENAME=\"${MA_ROOT}/partitions_16MB.csv\"\n")

# One model per run for the per-model CPU figure (task 2): -DWAKE_VARIANT=mosaico or hiesp.
# Without it both models run in one AFE (the dual bench build).
set(WAKE_VARIANT "" CACHE STRING "dual (empty), mosaico or hiesp")
file(WRITE "${CMAKE_BINARY_DIR}/wake_variant.defaults" "")
if(WAKE_VARIANT STREQUAL "mosaico")
    file(WRITE "${CMAKE_BINARY_DIR}/wake_variant.defaults" "CONFIG_WAKE_SPIKE_VARIANT_MOSAICO=y\n")
elseif(WAKE_VARIANT STREQUAL "hiesp")
    file(WRITE "${CMAKE_BINARY_DIR}/wake_variant.defaults" "CONFIG_WAKE_SPIKE_VARIANT_HIESP=y\n")
elseif(NOT WAKE_VARIANT STREQUAL "")
    message(FATAL_ERROR "WAKE_VARIANT must be empty, mosaico or hiesp, not '${WAKE_VARIANT}'")
endif()
set(SDKCONFIG_DEFAULTS
    "${MA_TEMPLATE}/sdkconfig.defaults;${CMAKE_CURRENT_LIST_DIR}/sdkconfig.defaults;${CMAKE_BINARY_DIR}/spike_partition.defaults;${CMAKE_BINARY_DIR}/wake_variant.defaults")

set(ESP_IRIS_BUILD_PROFILE "usb" CACHE STRING "ESP-Iris dependency profile" FORCE)
list(APPEND EXTRA_COMPONENT_DIRS
    "${MOSAICO_UTILS_ROOT}/ESP-Iris/components/esp_iris"
    "${MOSAICO_UTILS_ROOT}/esp-mosaico-vibe-mode/components/esp_mosaico_app_recovery"
    "${MOSAICO_UTILS_ROOT}/esp-mosaico-vibe-mode/components/esp_mosaico_boot"
    "${MA_ROOT}/components/ma_memprobe"
    "${MA_TEMPLATE}/components/spike_base")

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(spike_wakeword VERSION 0.1.0)
