idf_component_register(SRCS "main.c" "udp_streamer.c" "signal_proc.c"
                       INCLUDE_DIRS "."
                       REQUIRES audio_hal audio_board esp_peripherals esp_codec_dev esp_wifi esp_event nvs_flash driver esp_timer lwip)