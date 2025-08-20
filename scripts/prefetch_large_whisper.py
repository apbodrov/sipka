#!/usr/bin/env python3
import numpy as np
from faster_whisper import WhisperModel

# Prefetch and cache large-v3 model weights (CPU, int8)
# Then run a tiny dummy transcription to ensure all components are ready.

def main() -> None:
    print("[prefetch] Loading model large-v3 (int8, cpu)...", flush=True)
    model = WhisperModel("large-v3", device="cpu", compute_type="int8")
    print("[prefetch] Model loaded. Running a tiny warm-up transcription...", flush=True)
    # 1 second of silence at 16 kHz
    audio = np.zeros(16000, dtype=np.float32)
    segments, info = model.transcribe(
        audio,
        language="ru",
        vad_filter=True,
        beam_size=1,
        best_of=1,
        condition_on_previous_text=False,
        no_speech_threshold=0.5,
    )
    _ = list(segments)
    print("[prefetch] Warm-up done. Model cached.", flush=True)

if __name__ == "__main__":
    main()
