import asyncio
import json
import os
import socket
import struct
import time
from collections import deque
from typing import Deque, Tuple

from fastapi import FastAPI
from faster_whisper import WhisperModel
import uvicorn

APP_PORT = int(os.getenv("WHISPD_PORT", "9123"))
UDP_PORT = int(os.getenv("WHISPD_UDP", "9124"))
MODEL = os.getenv("WHISPD_MODEL", "base")
DEVICE = os.getenv("WHISPD_DEVICE", "cpu")

app = FastAPI()

# simple UDP ingest: receive 640-byte PCM frames, assemble into 2s windows
buffer: Deque[bytes] = deque()

from typing import Optional

model: Optional[WhisperModel] = None
last_text: Optional[str] = None
last_ts: float = 0.0


udp_task = None


@app.on_event("startup")
async def init_model():
    global model, udp_task
    model = WhisperModel(MODEL, device=DEVICE, compute_type=("int8" if DEVICE == "cpu" else "float16"))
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
async def last():
    return {"text": last_text or "", "ts": last_ts}


async def udp_server():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", UDP_PORT))
    sock.setblocking(False)
    loop = asyncio.get_running_loop()
    while True:
        data, addr = await loop.run_in_executor(None, sock.recvfrom, 2048)
        if len(data) >= 24:
            payload = data[24:]
        else:
            payload = data
        if len(payload) == 640:
            buffer.append(payload)
            if len(buffer) * 20 >= 2000:  # ~2s
                # concatenate and transcribe
                pcm = b"".join(buffer)
                buffer.clear()
                await transcribe_and_publish(pcm)


async def transcribe_and_publish(pcm_bytes: bytes):
    if model is None:
        return
    # Convert PCM16LE 16k mono bytes to numpy float32
    import numpy as np
    audio = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    segments, info = model.transcribe(audio, language="ru", vad_filter=False)
    text_parts = []
    for seg in segments:
        text_parts.append(seg.text)
    text = " ".join(text_parts)
    if text.strip():
        global last_text, last_ts
        last_text = text
        last_ts = time.time()
        print(f"ASR: {text}")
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
        print("ASR: (empty)")


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=APP_PORT)
