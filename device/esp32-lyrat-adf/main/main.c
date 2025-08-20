#include <stdio.h>
#include <string.h>
#include <math.h>
#include "sdkconfig.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "nvs_flash.h"
#include "esp_wifi.h"
#include "esp_netif.h"
#include "esp_event.h"
#include "esp_system.h"
#include "esp_log.h"
#include "driver/i2s_std.h"
#include "esp_timer.h"
#include "esp_task_wdt.h"

#include "audio_hal.h"
#include "esxxx_common.h"
#include "es8388.h"
#include "board.h"
#include "udp_streamer.h"
#include "signal_proc.h"

static const char *TAG = "SIPKA";

#define I2S_SAMPLE_RATE     16000
#define I2S_CHANNELS        2
#define I2S_BITS            16

#ifndef CONFIG_WIFI_SSID
#define CONFIG_WIFI_SSID "DOMRU_052A"
#endif
#ifndef CONFIG_WIFI_PASSWORD
#define CONFIG_WIFI_PASSWORD "28918851"
#endif
#ifndef CONFIG_SIPKA_SERVER_IP
#define CONFIG_SIPKA_SERVER_IP "192.168.0.254"
#endif
#ifndef CONFIG_SIPKA_SERVER_PORT
#define CONFIG_SIPKA_SERVER_PORT 9000
#endif
#ifndef CONFIG_SIPKA_DEVICE_ID
#define CONFIG_SIPKA_DEVICE_ID 1234
#endif
#ifndef CONFIG_I2S_BCK_PIN
#define CONFIG_I2S_BCK_PIN 5
#endif
#ifndef CONFIG_I2S_WS_PIN
#define CONFIG_I2S_WS_PIN 25
#endif
#ifndef CONFIG_I2S_MCLK_PIN
#define CONFIG_I2S_MCLK_PIN 0
#endif
#ifndef CONFIG_I2S_DATA_IN_PIN
#define CONFIG_I2S_DATA_IN_PIN 35
#endif
#ifndef CONFIG_I2S_DATA_OUT_PIN
#define CONFIG_I2S_DATA_OUT_PIN 26
#endif

#ifndef SIPKA_WIFI_SSID
#define SIPKA_WIFI_SSID CONFIG_WIFI_SSID
#endif
#ifndef SIPKA_WIFI_PASS
#define SIPKA_WIFI_PASS CONFIG_WIFI_PASSWORD
#endif

static void wifi_init_sta(void)
{
    esp_netif_init();
    esp_event_loop_create_default();
    (void)esp_netif_create_default_wifi_sta();
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    esp_wifi_init(&cfg);

    wifi_config_t wifi_config = { 0 };
    strncpy((char *)wifi_config.sta.ssid, SIPKA_WIFI_SSID, sizeof(wifi_config.sta.ssid));
    strncpy((char *)wifi_config.sta.password, SIPKA_WIFI_PASS, sizeof(wifi_config.sta.password));

    esp_wifi_set_mode(WIFI_MODE_STA);
    esp_wifi_set_config(WIFI_IF_STA, &wifi_config);
    esp_wifi_start();
    esp_wifi_connect();
}

static i2s_chan_handle_t g_i2s_rx = NULL;
static void i2s_init(void)
{
    i2s_chan_config_t chan_cfg = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_0, I2S_ROLE_MASTER);
    chan_cfg.dma_desc_num = 8;
    chan_cfg.dma_frame_num = 1024;
    ESP_ERROR_CHECK(i2s_new_channel(&chan_cfg, NULL, &g_i2s_rx));

    i2s_std_config_t std_cfg = {
        .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(I2S_SAMPLE_RATE),
        .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_STEREO),
        .gpio_cfg = {
            .mclk = CONFIG_I2S_MCLK_PIN,
            .bclk = CONFIG_I2S_BCK_PIN,
            .ws = CONFIG_I2S_WS_PIN,
            .dout = I2S_GPIO_UNUSED,
            .din = CONFIG_I2S_DATA_IN_PIN,
            .invert_flags = { .mclk_inv = false, .bclk_inv = false, .ws_inv = false },
        },
    };
    std_cfg.clk_cfg.clk_src = I2S_CLK_SRC_APLL;
    std_cfg.clk_cfg.mclk_multiple = I2S_MCLK_MULTIPLE_256;
    std_cfg.slot_cfg.slot_bit_width = I2S_SLOT_BIT_WIDTH_32BIT;
    ESP_ERROR_CHECK(i2s_channel_init_std_mode(g_i2s_rx, &std_cfg));
    ESP_ERROR_CHECK(i2s_channel_enable(g_i2s_rx));
    ESP_LOGI(TAG, "I2S(std) init ok: SR=%d, stereo, 16-bit data, 32-bit slot", I2S_SAMPLE_RATE);
}

void app_main(void)
{
    ESP_ERROR_CHECK(nvs_flash_init());
    // Init LyraT board and ES8388 codec (enable ADC path)
    audio_board_handle_t board = audio_board_init();
    audio_hal_handle_t hal = board->audio_hal;
    // Configure codec I2S iface to 16k/16bit I2S; use ENCODE (ADC-only) to avoid DAC noise
    audio_hal_codec_i2s_iface_t iface = {
        .mode = AUDIO_HAL_MODE_SLAVE,
        .fmt = AUDIO_HAL_I2S_NORMAL,
        .samples = AUDIO_HAL_16K_SAMPLES,
        .bits = AUDIO_HAL_BIT_LENGTH_16BITS,
    };
    audio_hal_codec_iface_config(hal, AUDIO_HAL_CODEC_MODE_ENCODE, &iface);
    audio_hal_ctrl_codec(hal, AUDIO_HAL_CODEC_MODE_ENCODE, AUDIO_HAL_CTRL_START);
    // Configure ES8388 ADC for differential MIC1/MIC2 and power settings
    es8388_config_adc_input(AUDIO_HAL_ADC_INPUT_DIFFERENCE);
    es8388_write_reg(ES8388_ADCCONTROL4, 0x0c); // I2S, 16-bit
    es8388_write_reg(ES8388_ADCCONTROL5, 0x02); // Single speed, ratio=256
    es8388_write_reg(ES8388_ADCPOWER, 0x00);    // Power up ADC and MIC bias
    es8388_set_mic_gain(MIC_GAIN_24DB);
    // Set ADC digital volume to 0 dB both channels
    es8388_write_reg(ES8388_ADCCONTROL8, 0x20);
    es8388_write_reg(ES8388_ADCCONTROL9, 0x20);
    ESP_LOGI(TAG, "ADC input: MIC1/MIC2, gain=24dB");
    // Ensure DAC path is muted and PA powered down to eliminate headphone hiss when not used
    audio_hal_set_volume(hal, 40);
    audio_hal_set_mute(hal, true);
    es8388_pa_power(false);
    wifi_init_sta();
    i2s_init();

    udp_streamer_config_t cfg = {
        .server_ip = CONFIG_SIPKA_SERVER_IP,
        .server_port = CONFIG_SIPKA_SERVER_PORT,
        .device_id = CONFIG_SIPKA_DEVICE_ID,
        .stream_id = 0,
        .frame_ms = 20,
    };
    udp_streamer_init(&cfg);

    // With 32-bit slot and 16-bit data, each channel occupies 4 bytes per sample
    size_t bytes_per_frame = (I2S_SAMPLE_RATE / 1000) * 4 /*bytes/slot*/ * I2S_CHANNELS * 20; // 20ms @16k stereo
    // Allocate buffer matching bytes_per_frame (32-bit slot -> 4 bytes per channel sample)
    static uint8_t i2s_storage[ (I2S_SAMPLE_RATE / 1000) * 4 * I2S_CHANNELS * 20 ];
    uint8_t *i2s_buf = i2s_storage;
    static int16_t left16k[320];
    static int16_t right16k[320];

    int32_t vad_state = 0;
    uint32_t vad_count = 0;
    int64_t last_hb = esp_timer_get_time();
    int64_t last_frame_us = esp_timer_get_time();
    int64_t last_rms_log = esp_timer_get_time();
    int rms_l_last = 0, rms_r_last = 0;
    char ip_str[16] = "";
    char prev_ip[16] = "";
    wifi_ap_record_t ap;

    uint32_t frames_since_log = 0;
    while (1) {
        size_t nread = 0;
        size_t bytes_read = 0;
        esp_err_t ir = i2s_channel_read(g_i2s_rx, i2s_buf, bytes_per_frame, &bytes_read, pdMS_TO_TICKS(10));
        nread = bytes_read;
        if (ir == ESP_OK && nread == bytes_per_frame) {
            last_frame_us = esp_timer_get_time();
            // Deinterleave stereo 16k into two 320-sample mono frames
            int32_t *st32 = (int32_t*)i2s_buf;
            // Auto-detect alignment (MSB vs LSB in 32-bit slot) per frame
            int64_t sum_abs_hi = 0, sum_abs_lo = 0;
            for (int i = 0; i < 320; ++i) {
                int16_t l_hi = (int16_t)(st32[2*i] >> 16);
                int16_t r_hi = (int16_t)(st32[2*i + 1] >> 16);
                int16_t l_lo = (int16_t)(st32[2*i] & 0xFFFF);
                int16_t r_lo = (int16_t)(st32[2*i + 1] & 0xFFFF);
                sum_abs_hi += (l_hi < 0 ? -l_hi : l_hi) + (r_hi < 0 ? -r_hi : r_hi);
                sum_abs_lo += (l_lo < 0 ? -l_lo : l_lo) + (r_lo < 0 ? -r_lo : r_lo);
            }
            bool use_hi = sum_abs_hi > sum_abs_lo;
            for (int i = 0; i < 320; ++i) {
                if (use_hi) {
                    left16k[i] = (int16_t)(st32[2*i] >> 16);
                    right16k[i] = (int16_t)(st32[2*i + 1] >> 16);
                } else {
                    left16k[i] = (int16_t)(st32[2*i] & 0xFFFF);
                    right16k[i] = (int16_t)(st32[2*i + 1] & 0xFFFF);
                }
            }
            static bool logged_alignment = false;
            if (!logged_alignment) {
                ESP_LOGI(TAG, "I2S 32-bit slot alignment: %s", use_hi ? "MSB(hi16)" : "LSB(lo16)");
                logged_alignment = true;
            }
            // Apply AGC/noise gate
            signal_apply_agc(left16k, 320);
            signal_apply_agc(right16k, 320);
            // RMS and UDP send per channel
            double suml = 0.0, sumr = 0.0; for (int i = 0; i < 320; ++i) { double vl = left16k[i]; double vr = right16k[i]; suml += vl*vl; sumr += vr*vr; }
            int rms_l = (int)(sqrt(suml / 320.0));
            int rms_r = (int)(sqrt(sumr / 320.0));
            ESP_LOGD(TAG, "rms_l=%d rms_r=%d", rms_l, rms_r);
            rms_l_last = rms_l; rms_r_last = rms_r;
            uint8_t flags = 0; if (vad_state == 0) { flags |= 0x01; vad_state = 1; vad_count++; }
            udp_streamer_send(left16k, 640, flags, 0x01);
            udp_streamer_send(right16k, 640, 0, 0x02);
        } else if (ir != ESP_OK || nread == 0) {
            // no data this tick
        }
        int64_t now = esp_timer_get_time();
        // If no frames for > 2 seconds, log once
        if (now - last_frame_us > 2*1000*1000) {
            ESP_LOGW(TAG, "no audio frames for %lld ms", (now - last_frame_us)/1000);
            last_frame_us = now; // avoid spamming
            udp_streamer_send_log("no_frames=1");
        }
        // Send RMS once per second as compact STATS lines
        if (now - last_rms_log > 1000*1000) {
            char lb[32]; snprintf(lb, sizeof(lb), "rms_l=%d", rms_l_last); udp_streamer_send_log(lb);
            char rb[32]; snprintf(rb, sizeof(rb), "rms_r=%d", rms_r_last); udp_streamer_send_log(rb);
            last_rms_log = now;
        }
        if (now - last_hb > 5*1000*1000) {
            // read IP from sta
            esp_netif_ip_info_t ip;
            if (esp_netif_get_ip_info(esp_netif_get_handle_from_ifkey("WIFI_STA_DEF"), &ip) == ESP_OK) {
                uint32_t a = ip.ip.addr;
                snprintf(ip_str, sizeof(ip_str), "%lu.%lu.%lu.%lu",
                         (unsigned long)((a)&0xFF),
                         (unsigned long)((a>>8)&0xFF),
                         (unsigned long)((a>>16)&0xFF),
                         (unsigned long)((a>>24)&0xFF));
            }
            int rssi = 0;
            if (esp_wifi_sta_get_ap_info(&ap) == ESP_OK) { rssi = ap.rssi; }
            uint32_t uptime_ms = (uint32_t)(now/1000);
            if (strcmp(ip_str, prev_ip) != 0 && ip_str[0] != '\0') {
                ESP_LOGI(TAG, "WiFi IP: %s RSSI: %d dBm", ip_str, rssi);
                strncpy(prev_ip, ip_str, sizeof(prev_ip));
            }
            udp_streamer_send_heartbeat();
            udp_streamer_send_stats(vad_count, 0, ip_str, rssi, uptime_ms);
            ESP_LOGI(TAG, "HB+STATS sent: ip=%s rssi=%d vad_count=%lu", ip_str, rssi, (unsigned long)vad_count);
            last_hb = now;
        }
        // Feed WDT / yield CPU
        vTaskDelay(1);
    }
}
