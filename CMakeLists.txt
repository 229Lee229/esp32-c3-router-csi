cmake_minimum_required(VERSION 3.16)

set(IDF_TARGET "esp32c3")
set(OTA_VERSION "1.0.0" CACHE STRING "OTA firmware version, e.g. 1.0.1")
string(LENGTH "${OTA_VERSION}" OTA_VERSION_LENGTH)
if(OTA_VERSION_LENGTH GREATER 27 OR NOT OTA_VERSION MATCHES "^[0-9A-Za-z][0-9A-Za-z._-]*$")
    message(FATAL_ERROR "Invalid OTA_VERSION. Use 1 to 27 letters, digits, dots, underscores or hyphens.")
endif()
# Distinguish OTA-capable builds from the earlier single-slot application.
set(PROJECT_VER "ota-${OTA_VERSION}")
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
idf_build_set_property(MINIMAL_BUILD ON)
project(esp32c3_router_csi)

# Keep all three artifacts in sync, including after changing OTA_VERSION.
idf_build_get_property(idf_python PYTHON)
add_custom_target(ota_files ALL
    COMMAND "${idf_python}" -B "${CMAKE_CURRENT_SOURCE_DIR}/tools/pack_firmware.py"
            "${CMAKE_BINARY_DIR}/${PROJECT_NAME}.bin"
    BYPRODUCTS "${CMAKE_BINARY_DIR}/${PROJECT_NAME}.fw" "${CMAKE_BINARY_DIR}/${PROJECT_NAME}.hex"
    COMMENT "Validate and package the application as C3FW and Intel HEX"
    VERBATIM)
add_dependencies(ota_files app)
