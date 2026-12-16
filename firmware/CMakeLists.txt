# ESP32-S3 LDN radio frontend firmware (bedROP LDN host).
# Based on kazuma's NX2 firmware; see main/ provenance headers.
# ESP-IDF version is pinned: internal Wi-Fi APIs used for the static
# CCMP key installation may change ABI between releases.
# See docs/architecture.md and firmware/README.md.
cmake_minimum_required(VERSION 3.16)

# Pinned to ESP-IDF v6.1.x (development environment: v6.1.1, confirmed
# 2026-12-06). Internal Wi-Fi APIs may change ABI between minor releases.
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
if(NOT IDF_VERSION_MAJOR EQUAL 6 OR NOT IDF_VERSION_MINOR EQUAL 1)
  message(FATAL_ERROR
    "ESP-IDF v6.1.x required, found ${IDF_VERSION}. "
    "See docs/architecture.md for the version pin rationale.")
endif()
project(bedrop_esp32_radio)
