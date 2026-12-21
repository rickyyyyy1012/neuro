"""Run by tests/test_stt_real_vad.py inside stt/.venv: the real sidecar start-up, warm-up, VAD
and Whisper, with a stand-in microphone that plays recorded speech in real time. Never opens a
real mic. Prints one JSON object per sidecar event. Usage: stt_vad_driver.py <GAIN>"""

import importlib.util
import json
import os
from pathlib import Path
import sys
import threading
import time
import types

os.environ["HF_HUB_OFFLINE"] = "1"  # cached model only: tests make no network calls


def main() -> None:
    import numpy as np
    import soundfile as sf

    root = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(root / "stt"))
    import stt_service as svc

    # Speech that ships with RealtimeSTT, scaled (and clipped, if loud), with 1.5 s of room noise after.
    package = Path(importlib.util.find_spec("RealtimeSTT").origin).parent
    speech, rate = sf.read(package / "assets" / "warmup_audio.wav", dtype="float32")
    assert rate == svc.SAMPLE_RATE and speech.ndim == 1
    audio = np.concatenate([speech * float(sys.argv[1]), np.zeros(int(1.5 * rate))]) * 32767
    audio += np.random.default_rng(1).normal(0, 20, len(audio))
    pcm = np.clip(audio, -32768, 32767).astype(np.int16).tobytes()
    size = svc.BLOCK_FRAMES * 2

    class Mic:
        def __init__(self, callback, **_kwargs):
            self.callback = callback

        def start(self) -> None:
            threading.Thread(target=self.play, daemon=True).start()

        def play(self) -> None:
            begin = time.perf_counter()
            for n, at in enumerate(range(0, len(pcm) - size + 1, size), start=1):
                self.callback(pcm[at:at + size], svc.BLOCK_FRAMES, None, None)
                time.sleep(max(0.0, begin + n * svc.BLOCK_FRAMES / rate - time.perf_counter()))

        def stop(self) -> None: ...

        def close(self) -> None: ...

    sys.modules["sounddevice"] = types.SimpleNamespace(
        query_devices=lambda: [{"name": "Test", "max_input_channels": 1, "hostapi": 0}],
        query_hostapis=lambda: [{"name": "Test"}],
        check_input_settings=lambda **_kwargs: None,
        default=types.SimpleNamespace(device=[0, 0]),
        RawInputStream=Mic,
    )

    def emit(event) -> None:
        print(json.dumps(event), flush=True)
        if event["type"] in ("transcript", "error"):
            controller.command("QUIT")

    controller = svc.Controller(emit)
    guard = threading.Timer(35, controller.stopping.set)  # no speech detected: end, don't hang
    guard.daemon = True
    guard.start()
    code = svc.run_realtime(controller, svc.parse_args([]))
    sys.stdout.flush()
    os._exit(code)


if __name__ == "__main__":  # RealtimeSTT spawns worker processes that re-import this file
    main()
