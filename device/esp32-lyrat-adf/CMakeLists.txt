cmake_minimum_required(VERSION 3.16)

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
# Add ESP-ADF components
if(NOT DEFINED ENV{ADF_PATH})
  message(FATAL_ERROR "ADF_PATH is not set. Install ESP-ADF and export ADF_PATH.")
endif()
set(EXTRA_COMPONENT_DIRS 
    $ENV{ADF_PATH}/components
    $ENV{ADF_PATH}/components/audio_board
    $ENV{ADF_PATH}/components/esp_peripherals)

# Relax warnings from some ADF components under GCC 13
idf_build_set_property(COMPILE_OPTIONS "-Wno-error" APPEND)
idf_build_set_property(COMPILE_OPTIONS "-Wno-error=return-type" APPEND)
idf_build_set_property(COMPILE_OPTIONS "-Wno-int-conversion" APPEND)
idf_build_set_property(COMPILE_DEFINITIONS "CONFIG_FREERTOS_ENABLE_BACKWARD_COMPATIBILITY=1" APPEND)
idf_build_set_property(COMPILE_DEFINITIONS "portTICK_RATE_MS=portTICK_PERIOD_MS" APPEND)
idf_build_set_property(COMPILE_DEFINITIONS "xTimerHandle=TimerHandle_t" APPEND)

project(sipka_esp32_lyrat)
