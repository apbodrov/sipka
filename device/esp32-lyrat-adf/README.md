### SIPKA ESP32 LyraT (ES8388) firmware

- I2S 48kHz stereo capture, downmix+decimate to 16k mono
- 20 ms PCM16LE frames via UDP with 24-byte SIPKA header
- WebRTC VAD placeholder (energy threshold), simple AGC
- Heartbeat every 5s; stats frame increments VAD count

Build/flash:
```bash
export IDF_PATH=~/esp/esp-idf
export ADF_PATH=~/esp/esp-adf
. $IDF_PATH/export.sh
idf.py -D SDKCONFIG_DEFAULTS=sdkconfig.defaults set-target esp32 build flash monitor
```

Config via `sdkconfig.defaults` or menuconfig:
- `CONFIG_ESP_WIFI_SSID`, `CONFIG_ESP_WIFI_PASSWORD`
- `CONFIG_SIPKA_SERVER_IP`, `CONFIG_SIPKA_SERVER_PORT`, `CONFIG_SIPKA_DEVICE_ID`
- I2S pins for LyraT: adjust `CONFIG_I2S_*` if needed
