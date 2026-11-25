# Throwaway project for the esp-sr / esp-dl / human_face_detect resolver question (FND-04).
# Not flashable, not part of the product build (D-12): nothing outside spikes/ refers to it.
cmake_minimum_required(VERSION 3.16)

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(resolver_spike)
