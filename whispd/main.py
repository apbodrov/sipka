import asyncio
import json
import os
import socket
import struct
import time
from collections import deque, defaultdict
from typing import Deque, Tuple, Dict, Optional

from fastapi import FastAPI
from faster_whisper import WhisperModel
import uvicorn

APP_PORT = int(os.getenv("WHISPD_PORT", "9123"))
UDP_PORT = int(os.getenv("WHISPD_UDP", "9124"))
MODEL = os.getenv("WHISPD_MODEL", "medium")
DEVICE = os.getenv("WHISPD_DEVICE", "cpu")
WINDOW_MS = int(os.getenv("WHISPD_WINDOW_MS", "2000"))  # transcription window per channel
STEP_MS = int(os.getenv("WHISPD_STEP_MS", "500"))       # stride between transcriptions per channel
MAX_CONCURRENCY = int(os.getenv("WHISPD_MAX_CONCURRENCY", "1"))

app = FastAPI()

"""
UDP header (little-endian), 24 bytes:
 0..3  magic 0xA11D5EED
 4..5  version
 6..7  header_len (bytes)
 8..11 device_id (u32)
 12    stream_id (u8)
 13    flags (u8)
 14..17 seq (u32)
 18..21 ts_ms (u32)
 22    chan_mask (u8)  bit0=left/MIC1, bit1=right/MIC2
 23    reserved
payload: PCM16LE mono 20ms @16kHz -> 640 bytes
"""

Header = Tuple[int, int, int]
# buffers keyed by (device_id, stream_id, channel_index)
buffers: Dict[Header, Deque[bytes]] = defaultdict(lambda: deque(maxlen=800))
inflight: Dict[Header, bool] = defaultdict(bool)
last_submit: Dict[Header, float] = defaultdict(float)

model: Optional[WhisperModel] = None
# last results per (device_id, stream_id, channel)
last_results: Dict[Header, Tuple[str, float]] = {}
last_scores: Dict[Header, float] = {}
sem: Optional[asyncio.Semaphore] = None


udp_task = None


@app.on_event("startup")
async def init_model():
    global model, udp_task, sem
    model = WhisperModel(MODEL, device=DEVICE, compute_type=("int8" if DEVICE == "cpu" else "float16"))
    sem = asyncio.Semaphore(MAX_CONCURRENCY)
    # start UDP ingest on the same loop
    udp_task = asyncio.create_task(udp_server())


@app.on_event("shutdown")
async def shutdown_event():
    global udp_task
    if udp_task is not None:
        udp_task.cancel()


@app.get("/health")
async def health():
    return {"status": "ok"}

@app.get("/last")
async def last(device_id: Optional[int] = None, stream_id: Optional[int] = None, channel: Optional[int] = None):
    if device_id is None or stream_id is None or channel is None:
        # return most recent overall
        if not last_results:
            return {"text": "", "ts": 0.0}
        key = max(last_results.items(), key=lambda kv: kv[1][1])[0]
        txt, ts = last_results[key]
        return {"device_id": key[0], "stream_id": key[1], "channel": key[2], "text": txt, "ts": ts}
    key = (int(device_id), int(stream_id), int(channel))
    txt, ts = last_results.get(key, ("", 0.0))
    return {"device_id": key[0], "stream_id": key[1], "channel": key[2], "text": txt, "ts": ts}

@app.get("/last_all")
async def last_all():
    return {
        f"{k[0]}:{k[1]}:{k[2]}": {"text": v[0], "ts": v[1]} for k, v in last_results.items()
    }

@app.get("/best")
async def best():
    if not last_scores:
        return {"text": "", "ts": 0.0}
    key = max(last_scores.items(), key=lambda kv: kv[1])[0]
    txt, ts = last_results.get(key, ("", 0.0))
    return {"device_id": key[0], "stream_id": key[1], "channel": key[2], "text": txt, "ts": ts, "score": last_scores.get(key, 0.0)}


async def udp_server():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", UDP_PORT))
    sock.setblocking(False)
    loop = asyncio.get_running_loop()
    MAGIC = 0xA11D5EED
    while True:
        data, addr = await loop.run_in_executor(None, sock.recvfrom, 4096)
        if len(data) < 24:
            continue
        magic = int.from_bytes(data[0:4], 'little')
        if magic != MAGIC:
            continue
        header_len = int.from_bytes(data[6:8], 'little')
        device_id = int.from_bytes(data[8:12], 'little')
        stream_id = data[12]
        chan_mask = data[22]
        payload = data[header_len:]
        if len(payload) != 640:
            continue
        # For current firmware we get separate frames per channel; handle both generally
        for ch_index in (0, 1):
            if (chan_mask >> ch_index) & 0x1:
                key: Header = (device_id, stream_id, ch_index)
                buffers[key].append(payload)
                # Trigger transcription when window reached and stride passed
                if len(buffers[key]) * 20 >= WINDOW_MS and not inflight[key]:
                    now = time.time()
                    if now - last_submit[key] >= (STEP_MS / 1000.0):
                        # take last WINDOW_MS worth of frames
                        need = WINDOW_MS // 20
                        frames = list(buffers[key])[-need:]
                        pcm = b"".join(frames)
                        last_submit[key] = now
                        asyncio.create_task(transcribe_and_publish(key, pcm))
        # Prefer the louder channel per window; optionally build a mix
        if ((chan_mask & 0x03) != 0):
            need = WINDOW_MS // 20
            import array, numpy as np
            cands = []
            for ch_index in (0, 1):
                key = (device_id, stream_id, ch_index)
                if key in buffers and len(buffers[key]) >= need:
                    b = b"".join(list(buffers[key])[-need:])
                    arr = array.array('h'); arr.frombytes(b)
                    if len(arr) > 0:
                        rms = float(np.sqrt(np.mean(np.square(np.asarray(arr, dtype=np.int16).astype(np.float32)))))
                        cands.append((rms, key, b))
            # also consider a simple average mix if both present
            if len(cands) == 2:
                (r1,k1,b1),(r2,k2,b2)=cands
                n = min(len(b1)//2, len(b2)//2)
                if n>0:
                    a1 = array.array('h'); a1.frombytes(b1)
                    a2 = array.array('h'); a2.frombytes(b2)
                    mix = array.array('h', (int((int(a1[i])+int(a2[i]))/2) for i in range(n)))
                    mrms = float(np.sqrt(np.mean(np.square(np.asarray(mix, dtype=np.int16).astype(np.float32)))))
                    cands.append((mrms, (device_id, stream_id, 2), mix.tobytes()))
            if cands:
                # pick the highest RMS candidate and transcribe if stride passed
                rms, best_key, pcm = max(cands, key=lambda t: t[0])
                now = time.time()
                if not inflight[best_key] and now - last_submit[best_key] >= (STEP_MS/1000.0):
                    last_submit[best_key] = now
                    asyncio.create_task(transcribe_and_publish(best_key, pcm))


async def transcribe_and_publish(key: Header, pcm_bytes: bytes):
    if model is None or sem is None:
        return
    if inflight[key]:
        return
    inflight[key] = True
    try:
        async with sem:
            # Convert PCM16LE 16k mono bytes to numpy float32
            import numpy as np
            audio = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
            # Normalize quietly up if too low
            rms = float(np.sqrt(np.mean(audio**2)) + 1e-9)
            if rms < 0.02:
                audio = audio * (0.1 / rms)
            segments, info = model.transcribe(
                audio,
                language="ru",
                vad_filter=False,
                beam_size=3,
                best_of=3,
                temperature=[0.0, 0.2, 0.4],
                condition_on_previous_text=False,
                no_speech_threshold=0.4,
            )
            # Build text and a confidence proxy
            seg_list = list(segments)
            text = " ".join(seg.text for seg in seg_list).strip()
            import numpy as np
            if seg_list:
                avg_logprob = float(np.mean([getattr(s, 'avg_logprob', -1.0) for s in seg_list]))
                no_speech = float(np.mean([getattr(s, 'no_speech_prob', 0.0) for s in seg_list]))
            else:
                avg_logprob, no_speech = -1.0, 1.0
            # Light post-cleanup and filtering of gibberish
            def clean_text(t: str) -> str:
                t = t.replace("  ", " ").strip()
                # collapse >3 repeating chars
                import re
                t = re.sub(r"(.)\1{3,}", r"\1\1\1", t)
                return t
            def ru_ratio(t: str) -> float:
                import re
                cyr = len(re.findall(r"[А-Яа-яЁё]", t))
                letters = len(re.findall(r"[A-Za-zА-Яа-яЁё]", t))
                return (cyr / letters) if letters else 0.0
            text = clean_text(text)
            score = avg_logprob - 0.5*no_speech + 0.1*ru_ratio(text)
            if not text or score < -0.8:
                text = ""
            ts_now = time.time()
            if text:
                last_results[key] = (text, ts_now)
                last_scores[key] = score
                dev, stream, ch = key
                print(f"ASR d={dev} s={stream} ch={ch}: {text}")
                # Send to intentd then actionsd
                try:
                    import requests
                    resp = requests.post("http://127.0.0.1:9130/detect", json={"text": text}, timeout=1.5)
                    if resp.ok:
                        det = resp.json()
                        if det.get("intent"):
                            requests.post("http://127.0.0.1:9135/act", json={"name": det["intent"], "slots": det.get("slots", {})}, timeout=1.5)
                except Exception as e:
                    print(f"route error: {e}")
            else:
                print(f"ASR d={key[0]} s={key[1]} ch={key[2]}: (empty)")
    finally:
        inflight[key] = False


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=APP_PORT)
