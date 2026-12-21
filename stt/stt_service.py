"""Local speech-to-text sidecar for the companion orb.

Runs in its own Python 3.12 venv (``stt/.venv``): RealtimeSTT / faster-whisper / ONNX do not
target the main app's Python. The orb server (``core/stt_sidecar.py``) spawns it, reads its
stdout and writes commands to its stdin. Nothing here calls a cloud service: transcription is
faster-whisper on the CPU (int8), and the mic is captured locally with sounddevice.

Protocol (one JSON object per line on stdout; logs go to stderr only)::

    {"type": "ready"}                      model loaded, mic stream open
    {"type": "speech_start"}               voice activity began (a recording started)
    {"type": "speech_end"}                 the recording stopped (silence)
    {"type": "transcript", "text": "..."}  final text of one utterance ("" = nothing usable)
    {"type": "error", "error": "..."}      fatal or per-utterance problem

stdin commands (one per line): ``PAUSE``, ``RESUME``, ``QUIT``. EOF on stdin = QUIT, so the
sidecar never outlives the orb server. While paused no mic audio is fed to the recorder (the
orb is speaking, so its own TTS is never transcribed); an utterance that a PAUSE cut short is
reported as ``{"type": "transcript", "text": ""}``.

stdin is polled without a blocking read: on Windows a thread stuck in ``ReadFile`` on stdin
blocks every ``CreateProcess`` that inherits the std handles, and RealtimeSTT starts worker
processes (same trap as the orb server's parent pipe, see HANDOFF.md).

Usage::

    stt/.venv/Scripts/python.exe stt/stt_service.py [--model base.en] [--language en]
        [--silence 0.6] [--fake]

``--fake`` skips RealtimeSTT and the microphone (protocol checks / tests only).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from typing import Any, Callable, TextIO

SAMPLE_RATE = 16000
BLOCK_FRAMES = 512  # 32 ms of 16 kHz mono PCM16
STDIN_POLL_S = 0.05
SHUTDOWN_GRACE_S = 3.0
COMMANDS = ("PAUSE", "RESUME", "QUIT")


def log(message: str) -> None:
    print(f"stt: {message}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------- stdout protocol


class Emitter:
    """Thread-safe JSON-lines writer on the *real* stdout."""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream
        self._lock = threading.Lock()

    def emit(self, event: dict[str, Any]) -> None:
        line = json.dumps(event, ensure_ascii=False)
        with self._lock:
            try:
                self._stream.write(line + "\n")
                self._stream.flush()
            except (OSError, ValueError):
                pass  # the server is gone; stdin EOF will stop us


def claim_stdout() -> TextIO:
    """Keep fd 1 for the protocol only.

    Returns a writer on a duplicate of the original stdout, then points fd 1 (and
    ``sys.stdout``) at stderr, so anything a library prints, including in its worker
    processes, lands in the log instead of corrupting the JSON stream.
    """
    sys.stdout.flush()
    proto_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    return os.fdopen(proto_fd, "w", encoding="utf-8", buffering=1, newline="\n")


# ---------------------------------------------------------------- stdin commands


def parse_command(line: str) -> str | None:
    word = line.strip().upper()
    return word if word in COMMANDS else None


def stdin_available(stream: Any) -> int | None:
    """Bytes readable right now without blocking; None once the writer is gone (EOF)."""
    fd = stream.fileno()
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        import msvcrt

        handle = msvcrt.get_osfhandle(fd)
        available = wintypes.DWORD(0)
        ok = ctypes.windll.kernel32.PeekNamedPipe(  # type: ignore[attr-defined]
            wintypes.HANDLE(handle), None, 0, None, ctypes.byref(available), None
        )
        if not ok:
            return None  # broken pipe: the orb server is gone
        return int(available.value)
    import select

    readable, _w, _x = select.select([fd], [], [], 0)
    return 4096 if readable else 0


def watch_stdin(
    stream: Any,
    on_command: Callable[[str], None],
    on_eof: Callable[[], None],
    *,
    available: Callable[[Any], int | None] = stdin_available,
    poll_s: float = STDIN_POLL_S,
    stop: threading.Event | None = None,
) -> None:
    """Poll ``stream`` for command lines until EOF (or ``stop``); never blocks in read."""
    fd = stream.fileno()
    buf = b""
    while stop is None or not stop.is_set():
        try:
            n = available(stream)
            if n is None:
                break
            if n:
                chunk = os.read(fd, n)
                if not chunk:
                    break  # POSIX EOF
                buf += chunk
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    cmd = parse_command(raw.decode("utf-8", "replace"))
                    if cmd:
                        on_command(cmd)
                    elif raw.strip():
                        log(f"ignoring unknown command {raw.strip()[:32]!r}")
                continue
        except (OSError, ValueError):
            break
        time.sleep(poll_s)
    on_eof()


# ---------------------------------------------------------------- recorder control


class Controller:
    """Pause gate + recorder callbacks. Pure: no RealtimeSTT or audio imports."""

    def __init__(self, emit: Callable[[dict[str, Any]], None]) -> None:
        self.emit = emit
        self.paused = False
        self.recording = False
        self.drop_current = False
        self.stopping = threading.Event()
        self._feed: Callable[[bytes], None] | None = None

    def attach(self, feed: Callable[[bytes], None]) -> None:
        self._feed = feed

    # mic thread
    def on_audio(self, chunk: bytes) -> bool:
        """Feed one PCM16 chunk unless paused. Returns True if it was fed."""
        if self.paused or self.stopping.is_set() or self._feed is None:
            return False
        self._feed(chunk)
        return True

    # recorder callbacks
    def on_recording_start(self) -> None:
        self.recording = True
        self.drop_current = self.paused
        self.emit({"type": "speech_start"})

    def on_recording_stop(self) -> None:
        self.recording = False
        self.emit({"type": "speech_end"})

    def on_text(self, text: str) -> None:
        drop, self.drop_current = self.drop_current, False
        if drop:
            log("dropping an utterance that a PAUSE interrupted")
            text = ""
        self.emit({"type": "transcript", "text": (text or "").strip()})

    # stdin commands
    def command(self, cmd: str) -> None:
        if cmd == "PAUSE":
            self.paused = True
            if self.recording:
                self.drop_current = True  # half an utterance, maybe with our own voice in it
        elif cmd == "RESUME":
            self.paused = False
        elif cmd == "QUIT":
            self.stopping.set()


# ---------------------------------------------------------------- engines


def run_fake(controller: Controller) -> int:
    """No model, no mic: announce ready and wait for QUIT / EOF."""
    controller.emit({"type": "ready"})
    controller.stopping.wait()
    return 0


def run_realtime(controller: Controller, args: argparse.Namespace) -> int:  # pragma: no cover - needs mic + model
    try:
        import sounddevice as sd
        from RealtimeSTT import AudioToTextRecorder
    except ImportError as exc:
        controller.emit({"type": "error", "error": f"missing_dependency:{exc.name}"})
        return 2

    log(f"loading faster-whisper {args.model!r} (cpu, int8)")
    recorder = AudioToTextRecorder(
        model=args.model,
        language=args.language,
        device="cpu",
        compute_type="int8",
        use_microphone=False,
        spinner=False,
        enable_realtime_transcription=False,
        post_speech_silence_duration=args.silence,
        on_recording_start=controller.on_recording_start,
        on_recording_stop=controller.on_recording_stop,
        no_log_file=True,
    )
    controller.attach(lambda chunk: recorder.feed_audio(chunk, original_sample_rate=SAMPLE_RATE))

    def on_block(indata: Any, frames: int, _time: Any, status: Any) -> None:
        if status:
            log(f"mic status {status}")
        controller.on_audio(bytes(indata))

    try:
        stream = sd.RawInputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=BLOCK_FRAMES, callback=on_block
        )
        stream.start()
    except Exception as exc:  # noqa: BLE001 - no mic / device busy
        controller.emit({"type": "error", "error": f"mic_unavailable:{type(exc).__name__}"})
        _shutdown(recorder)
        return 3

    controller.emit({"type": "ready"})
    log("listening")

    def transcribe_loop() -> None:
        while not controller.stopping.is_set():
            try:
                text = recorder.text()
            except Exception as exc:  # noqa: BLE001
                if controller.stopping.is_set():
                    break
                controller.emit({"type": "error", "error": f"transcribe_failed:{type(exc).__name__}"})
                time.sleep(0.5)
                continue
            if controller.stopping.is_set():
                break
            controller.on_text(text)

    threading.Thread(target=transcribe_loop, name="stt-transcribe", daemon=True).start()
    controller.stopping.wait()
    log("stopping")
    try:
        stream.stop()
        stream.close()
    except Exception:  # noqa: BLE001
        pass
    _shutdown(recorder)
    return 0


def _shutdown(recorder: Any) -> None:  # pragma: no cover - needs RealtimeSTT
    """recorder.shutdown() can hang on a stuck worker: give it a few seconds, then move on."""
    done = threading.Event()

    def run() -> None:
        try:
            recorder.shutdown()
        except Exception:  # noqa: BLE001
            pass
        done.set()

    threading.Thread(target=run, daemon=True).start()
    if not done.wait(SHUTDOWN_GRACE_S):
        log("recorder shutdown timed out")


# ---------------------------------------------------------------- main


def _console_commands(controller: Controller) -> None:  # pragma: no cover - manual runs only
    for line in sys.stdin:
        cmd = parse_command(line)
        if cmd:
            controller.command(cmd)
    controller.stopping.set()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="stt_service.py")
    parser.add_argument("--model", default="base.en")
    parser.add_argument("--language", default="en")
    parser.add_argument("--silence", type=float, default=0.6, help="post-speech silence (s) that ends an utterance")
    parser.add_argument("--fake", action="store_true", help="no model or mic: protocol checks only")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    emitter = Emitter(claim_stdout())
    controller = Controller(emitter.emit)
    if sys.stdin.isatty():
        # Manual run from a console (not a pipe): a plain line reader is fine here.
        log("stdin is a console: type PAUSE / RESUME / QUIT")
        threading.Thread(target=_console_commands, args=(controller,), name="stt-console", daemon=True).start()
    else:
        threading.Thread(
            target=watch_stdin,
            args=(sys.stdin, controller.command, controller.stopping.set),
            kwargs={"stop": controller.stopping},
            name="stt-stdin",
            daemon=True,
        ).start()
    try:
        code = run_fake(controller) if args.fake else run_realtime(controller, args)
    except Exception as exc:  # noqa: BLE001
        emitter.emit({"type": "error", "error": f"crashed:{type(exc).__name__}"})
        log(f"crashed: {exc!r}")
        code = 1
    log(f"exit {code}")
    return code


if __name__ == "__main__":
    exit_code = main()
    sys.stderr.flush()
    # os._exit: RealtimeSTT worker threads/processes must not keep the sidecar alive.
    os._exit(exit_code)
