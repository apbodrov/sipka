#pragma once
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>

typedef struct {
    const char *server_ip;
    uint16_t server_port;
    uint32_t device_id;
    uint8_t stream_id;
    uint32_t frame_ms;
} udp_streamer_config_t;

void udp_streamer_init(const udp_streamer_config_t *cfg);
void udp_streamer_send(const int16_t *pcm16, size_t bytes, uint8_t flags, uint8_t chan_mask);
void udp_streamer_send_heartbeat(void);
void udp_streamer_send_stats(uint32_t vad_count, uint32_t loss_tx,
                             const char *ip_str, int rssi_dbm, uint32_t uptime_ms);
void udp_streamer_send_log(const char *msg);
