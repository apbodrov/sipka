#include "udp_streamer.h"
#include <string.h>
#include <arpa/inet.h>
#include "lwip/sockets.h"
#include "esp_system.h"
#include "esp_log.h"
#include "esp_timer.h"

static const char *TAG_US = "udp";

static struct {
    int sock;
    struct sockaddr_in dest;
    uint32_t seq;
    udp_streamer_config_t cfg;
} g;

#pragma pack(push,1)
struct sipka_hdr {
    uint32_t magic;      // 0xA11D5EED
    uint16_t version;    // 1
    uint16_t header_len; // 24
    uint32_t device_id;
    uint8_t  stream_id;
    uint8_t  flags;      // START|END|HEARTBEAT|STATS bits
    uint32_t seq;
    uint32_t ts_ms;
    uint8_t  chan_mask;
    uint8_t  reserved;
};
#pragma pack(pop)

void udp_streamer_init(const udp_streamer_config_t *cfg)
{
    memset(&g, 0, sizeof(g));
    g.sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
    g.dest.sin_family = AF_INET;
    g.dest.sin_port = htons(cfg->server_port);
    if (cfg->server_ip && cfg->server_ip[0] != '\0') {
        g.dest.sin_addr.s_addr = inet_addr(cfg->server_ip);
    } else {
        int yes = 1;
        setsockopt(g.sock, SOL_SOCKET, SO_BROADCAST, &yes, sizeof(yes));
        g.dest.sin_addr.s_addr = INADDR_BROADCAST; // 255.255.255.255
    }
    g.cfg = *cfg;
    g.seq = 0;
}

static void fill_header(struct sipka_hdr *h, uint8_t flags, uint8_t chan_mask)
{
    // Protocol uses little-endian fields
    h->magic = 0xA11D5EED;
    h->version = 1;
    h->header_len = 24;
    h->device_id = g.cfg.device_id;
    h->stream_id = g.cfg.stream_id;
    h->flags = flags;
    h->seq = g.seq++;
    uint64_t us = esp_timer_get_time();
    h->ts_ms = (uint32_t)(us / 1000);
    h->chan_mask = chan_mask;
    h->reserved = 0;
}

void udp_streamer_send(const int16_t *pcm16, size_t bytes, uint8_t flags, uint8_t chan_mask)
{
    uint8_t buf[24 + 640];
    struct sipka_hdr *h = (struct sipka_hdr*)buf;
    fill_header(h, flags, chan_mask);
    size_t payload = bytes > 640 ? 640 : bytes;
    memcpy(buf + 24, pcm16, payload);
    sendto(g.sock, buf, 24 + payload, 0, (struct sockaddr*)&g.dest, sizeof(g.dest));
}

void udp_streamer_send_heartbeat(void)
{
    uint8_t buf[24];
    struct sipka_hdr *h = (struct sipka_hdr*)buf;
    fill_header(h, 0x04 /*HEARTBEAT*/, 0);
    sendto(g.sock, buf, 24, 0, (struct sockaddr*)&g.dest, sizeof(g.dest));
}

void udp_streamer_send_stats(uint32_t vad_count, uint32_t loss_tx,
                             const char *ip_str, int rssi_dbm, uint32_t uptime_ms)
{
    // Send STATS with small JSON payload
    char json[160];
    int n = snprintf(json, sizeof(json),
                     "{\"ip\":\"%s\",\"rssi\":%d,\"uptime\":%lu,\"vad_count\":%lu,\"loss_tx\":%lu}",
                     ip_str ? ip_str : "", rssi_dbm,
                     (unsigned long)uptime_ms, (unsigned long)vad_count, (unsigned long)loss_tx);
    if (n < 0) return;
    size_t json_len = (size_t)n;
    uint8_t buf[24 + 200];
    struct sipka_hdr *h = (struct sipka_hdr*)buf;
    fill_header(h, 0x08 /*STATS*/, 0);
    memcpy(buf + 24, json, json_len);
    sendto(g.sock, buf, 24 + json_len, 0, (struct sockaddr*)&g.dest, sizeof(g.dest));
}

void udp_streamer_send_log(const char *msg)
{
    size_t len = 0; while (msg[len] && len < 200) len++;
    uint8_t buf[24 + 200];
    struct sipka_hdr *h = (struct sipka_hdr*)buf;
    fill_header(h, 0x08 /*STATS as log carrier*/, 0);
    memcpy(buf + 24, msg, len);
    sendto(g.sock, buf, 24 + len, 0, (struct sockaddr*)&g.dest, sizeof(g.dest));
}
