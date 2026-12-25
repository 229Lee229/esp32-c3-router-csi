cmake_minimum_required(VERSION 3.16)

set(IDF_TARGET "esp32c3")
set(PROJECT_VER "ota-test")
set(SDKCONFIG "${CMAKE_BINARY_DIR}/sdkconfig")
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
idf_build_set_property(MINIMAL_BUILD ON)
# The production installer rejects the simulator image by project name.
project(esp32c3_simulator)
