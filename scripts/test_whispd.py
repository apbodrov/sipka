#!/usr/bin/env python3
import socket, time, os, struct
import wave

WHISPD_UDP = (os.getenv("WHISPD_UDP_HOST", "127.0.0.1"), int(os.getenv("WHISPD_UDP_PORT", "9124")))
SRC = "/root/sipka/runtime/last10s_right.wav"

# Header layout we parse on server:
# u32 magic, u16 version, u16 header_len, u32 device_id, u8 stream_id, u8 flags,
# u32 seq, u32 ts_ms, u8 chan_mask, u8 reserved => total 24 bytes

def read_wav_mono16k(path):
    with wave.open(path, 'rb') as w:
        assert w.getnchannels()==1 and w.getframerate()==16000 and w.getsampwidth()==2
        data = w.readframes(w.getnframes())
    return data

def make_header(device_id=1234, stream_id=0, flags=0, seq=0, ts_ms=0, chan_mask=1):
    MAGIC = 0xA11D5EED
    version = 1
    header_len = 24
    # pack parts then pad to 24
    part = struct.pack('<IHHI', MAGIC, version, header_len, device_id)
    part += struct.pack('<BB', stream_id & 0xFF, flags & 0xFF)
    part += struct.pack('<I', seq)
    part += struct.pack('<I', ts_ms & 0xFFFFFFFF)
    part += struct.pack('<B', chan_mask & 0xFF)
    part += struct.pack('<B', 0)
    assert len(part) == 24
    return part

def main():
    pcm = read_wav_mono16k(SRC)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    seq = 0
    ts0 = int(time.time()*1000)
    for i in range(0, len(pcm), 640):
        chunk = pcm[i:i+640]
        if len(chunk) < 640:
            break
        hdr = make_header(seq=seq, ts_ms=(ts0 + (i//640)*20), chan_mask=1)
        sock.sendto(hdr + chunk, WHISPD_UDP)
        seq += 1
        time.sleep(0.02)
    print("test stream sent")

if __name__ == '__main__':
    main()
