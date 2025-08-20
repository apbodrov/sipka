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
from multiprocessing import Process, Queue
import uvicorn
import traceback

APP_PORT = int(os.getenv("WHISPD_PORT", "9123"))
UDP_PORT = int(os.getenv("WHISPD_UDP", "9124"))
MODEL = os.getenv("WHISPD_MODEL", "small")
DEVICE = os.getenv("WHISPD_DEVICE", "cpu")
# Defaults tuned for lower latency; can be changed at runtime via /tune
WINDOW_MS = int(os.getenv("WHISPD_WINDOW_MS", "800"))   # transcription window per channel
STEP_MS = int(os.getenv("WHISPD_STEP_MS", "200"))       # stride between transcriptions per channel
MAX_CONCURRENCY = int(os.getenv("WHISPD_MAX_CONCURRENCY", "1"))
BEST_ENABLE = os.getenv("WHISPD_BEST", "1") not in ("0", "false", "False")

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
rx_count: int = 0

model: Optional[WhisperModel] = None  # only used in worker mode when embedded
# last results per (device_id, stream_id, channel)
last_results: Dict[Header, Tuple[str, float]] = {}
last_scores: Dict[Header, float] = {}
sem: Optional[asyncio.Semaphore] = None

# Worker queues
job_q: Optional[Queue] = None
res_q: Optional[Queue] = None
worker_procs: list[Process] = []


udp_task = None


@app.on_event("startup")
async def init_model():
    global model, udp_task, sem, job_q, res_q, worker_procs
    # Use external worker process(es) for ASR to keep HTTP/UDP loop responsive
    sem = asyncio.Semaphore(MAX_CONCURRENCY)
    job_q = Queue(maxsize=400)
    res_q = Queue(maxsize=400)
    # Number of worker processes (default 2)
    num_workers = int(os.getenv("WHISPD_WORKERS", os.getenv("WHISPD_MAX_CONCURRENCY", "2")))
    worker_procs = []
    for _ in range(max(1, num_workers)):
        p = Process(target=asr_worker, args=(MODEL, DEVICE, job_q, res_q), daemon=True)
        p.start()
        worker_procs.append(p)
    # start UDP ingest and result consumer on the same loop
    udp_task = asyncio.create_task(udp_server())
    asyncio.create_task(result_consumer())


@app.on_event("shutdown")
async def shutdown_event():
    global udp_task, worker_procs
    if udp_task is not None:
        udp_task.cancel()
    for p in worker_procs:
        if p.is_alive():
            p.terminate()
    for p in worker_procs:
        if p.is_alive():
            p.join(timeout=2)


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

@app.get("/buffers")
async def buffers_status():
    status = {}
    for k, dq in buffers.items():
        status[f"{k[0]}:{k[1]}:{k[2]}"] = len(dq)
    return status

@app.get("/stats")
async def stats():
    return {"rx_count": rx_count, "buffers": len(buffers), "window_ms": WINDOW_MS, "step_ms": STEP_MS, "best": BEST_ENABLE}


@app.post("/tune")
async def tune(body: dict):
    global WINDOW_MS, STEP_MS, BEST_ENABLE
    wm = int(body.get("window_ms", WINDOW_MS))
    sm = int(body.get("step_ms", STEP_MS))
    be = body.get("best")
    # clamp to sane bounds
    wm = max(200, min(4000, wm))
    sm = max(100, min(wm, sm))
    WINDOW_MS = wm
    STEP_MS = sm
    if be is not None:
        BEST_ENABLE = bool(be)
    return {"ok": True, "window_ms": WINDOW_MS, "step_ms": STEP_MS, "best": BEST_ENABLE}


async def udp_server():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", UDP_PORT))
    # Use blocking socket and call via thread executor for robustness
    sock.setblocking(True)
    loop = asyncio.get_running_loop()
    MAGIC = 0xA11D5EED
    while True:
        try:
            data, addr = await loop.run_in_executor(None, sock.recvfrom, 4096)
        except Exception as e:
            print(f"UDP recv error: {e}")
            await asyncio.sleep(0.01)
            continue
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
        # Count and log first few RX packets for diagnostics
        global rx_count
        rx_count += 1
        if rx_count <= 5 or rx_count % 100 == 0:
            print(f"RX#{rx_count} d={device_id} s={stream_id} cm={chan_mask:#04x} len={len(payload)}")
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
                        print(f"ENQ primary d={device_id} s={stream_id} ch={ch_index} frames={len(frames)}")
                        asyncio.create_task(enqueue_job(key, pcm))
        # Prefer the louder channel per window; optionally build a mix
        if BEST_ENABLE and ((chan_mask & 0x03) != 0):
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
                    print(f"ENQ best d={best_key[0]} s={best_key[1]} ch={best_key[2]} rms={rms:.1f}")
                    asyncio.create_task(enqueue_job(best_key, pcm))


async def enqueue_job(key: Header, pcm_bytes: bytes):
    if model is None or sem is None:
        # still allow enqueue even if local model is None, we use worker
        pass
    if inflight[key]:
        return
    inflight[key] = True
    try:
        # enqueue job to worker
        assert job_q is not None
        job_q.put_nowait((key, pcm_bytes))
    except Exception as e:
        print(f"enqueue error: {e}")
        inflight[key] = False

async def result_consumer():
    global res_q
    assert res_q is not None
    loop = asyncio.get_running_loop()
    while True:
        try:
            # Blocking get in executor to not block event loop
            item = await loop.run_in_executor(None, res_q.get)
            key, text, score, ts_now = item
            inflight[key] = False
            if text:
                last_results[key] = (text, ts_now)
                last_scores[key] = score
                dev, stream, ch = key
                print(f"ASR d={dev} s={stream} ch={ch}: {text}")
                # Forward to intent pipeline (best-effort)
                try:
                    import requests
                    resp = requests.post("http://127.0.0.1:9130/detect", json={"text": text}, timeout=1.5)
                    if resp.ok:
                        det = resp.json()
                        if det.get("intent"):
                            requests.post("http://127.0.0.1:9135/act", json={"name": det["intent"], "slots": det.get("slots", {})}, timeout=1.5)
                except Exception as e:
                    print(f"route error: {e}")
        except Exception as e:
            print(f"result_consumer error: {e}\n{traceback.format_exc()}")
            await asyncio.sleep(0.05)

def asr_worker(model_name: str, device: str, job_q: Queue, res_q: Queue) -> None:
    try:
        # Limit per-process thread usage to reduce oversubscription on CPU hosts
        import os as _os
        _os.environ.setdefault("OMP_NUM_THREADS", "6")
        _os.environ.setdefault("MKL_NUM_THREADS", "6")
        m = WhisperModel(model_name, device=device, compute_type=("int8" if device == "cpu" else "float16"))
        import numpy as np, time, re
        while True:
            key, pcm_bytes = job_q.get()
            # Convert PCM
            audio = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
            rms = float(np.sqrt(np.mean(audio**2)) + 1e-9)
            if rms < 0.02:
                audio = audio * (0.1 / rms)
            segs,_ = m.transcribe(audio, language="ru", vad_filter=False, beam_size=1, best_of=1, temperature=[0.0], condition_on_previous_text=False, no_speech_threshold=0.4)
            text = " ".join(s.text for s in segs).strip()
            # simple scoring
            def clean_text(t: str) -> str:
                t = t.replace("  ", " ").strip()
                t = re.sub(r"(.)\1{3,}", r"\1\1\1", t)
                return t
            text = clean_text(text)
            score = float(len(text)) / 100.0 if text else 0.0
            res_q.put((key, text, score, time.time()))
    except Exception as e:
        print(f"ASR worker fatal: {e}\n{traceback.format_exc()}")


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=APP_PORT)
