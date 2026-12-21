"""Local speech-to-text sidecar for the companion orb.

Runs in its own Python 3.12 venv (``stt/.venv``): RealtimeSTT / faster-whisper / ONNX do not
target the main app's Python. The orb server (``core/stt_sidecar.py``) spawns it, reads its
stdout and writes commands to its stdin. Nothing here calls a cloud service: transcription is
faster-whisper on the CPU (int8), and the mic is captured locally with sounddevice.

Protocol (one JSON object per line on stdout; logs go to stderr only)::

    {"type": "ready"}                      model loaded, recorder armed, mic stream open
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
        [--silence 0.6] [--device "High Definition Audio"] [--silero-sensitivity 0.4]
        [--list-devices] [--fake]

``--device`` is a case-insensitive substring of the input device name ("" = the Windows
default input). ``--list-devices`` prints every input device with its live level, then exits.
``--fake`` skips RealtimeSTT and the microphone (protocol checks / tests only).

Diagnostics on stderr: ``warming up model...`` then ``ready in <n> ms``, the chosen mic, ``feed_audio called: <n> bytes`` on the first
feed, ``RMS=<x> peak=<n>`` every ``METER_EVERY_S``, and a warning when the mic delivers digital
silence (a virtual / muted device: VAD can never fire, so nothing is transcribed).
"""

from __future__ import annotations

import argparse
from array import array
import json
import math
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
METER_EVERY_S = 5.0
SILENT_PEAK = 2  # |sample| <= this for SILENT_AFTER_S = digital silence, not a real mic
SILENT_AFTER_S = 8.0
WARMUP_SILENCE_S = 2.0  # stays under RealtimeSTT's 100-chunk queue limit
WARMUP_TIMEOUT_S = 30.0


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


# ---------------------------------------------------------------- mic diagnostics


def pcm16_level(chunk: bytes) -> tuple[float, int]:
    """(RMS in 0..1, peak |sample|) of little-endian mono PCM16."""
    samples = array("h")
    samples.frombytes(chunk[: len(chunk) - len(chunk) % 2])
    if sys.byteorder != "little":
        samples.byteswap()
    if not samples:
        return 0.0, 0
    peak = max(abs(v) for v in samples)
    rms = math.sqrt(sum(v * v for v in samples) / len(samples)) / 32768.0
    return rms, peak


class AudioMeter:
    """Turns mic chunks into occasional stderr lines, so a dead mic is visible in the log."""

    def __init__(
        self,
        log_fn: Callable[[str], None] = None,  # type: ignore[assignment]
        *,
        every_s: float = METER_EVERY_S,
        silent_after_s: float = SILENT_AFTER_S,
        clock: Callable[[], float] = time.monotonic,
        silent_hint: str = "",
    ) -> None:
        self.log = log_fn or log
        self.every_s = every_s
        self.silent_after_s = silent_after_s
        self.clock = clock
        self.silent_hint = silent_hint
        self._window_start: float | None = None
        self._sum_sq = 0.0
        self._count = 0
        self._peak = 0
        self._fed = 0
        self._first_fed = False
        self._loud_since_start = False
        self._started: float | None = None
        self._warned_silent = False

    def observe(self, chunk: bytes, fed: bool) -> None:
        now = self.clock()
        if self._started is None:
            self._started = self._window_start = now
        if fed:
            self._fed += 1
            if not self._first_fed:
                self._first_fed = True
                self.log(f"feed_audio called: {len(chunk)} bytes")
        rms, peak = pcm16_level(chunk)
        n = max(1, len(chunk) // 2)
        self._sum_sq += rms * rms * n
        self._count += n
        self._peak = max(self._peak, peak)
        if peak > SILENT_PEAK:
            self._loud_since_start = True
        if (
            not self._warned_silent
            and not self._loud_since_start
            and now - self._started >= self.silent_after_s
        ):
            self._warned_silent = True
            self.log(
                "WARNING mic delivers digital silence (peak <= %d for %.0f s): wrong or virtual "
                "input device, or the mic is muted. VAD cannot fire. Set [stt] device_name.%s"
                % (SILENT_PEAK, self.silent_after_s, self.silent_hint)
            )
        assert self._window_start is not None
        if now - self._window_start >= self.every_s:
            window_rms = math.sqrt(self._sum_sq / self._count) if self._count else 0.0
            self.log(f"RMS={window_rms:.5f} peak={self._peak} fed_chunks={self._fed}")
            self._window_start = now
            self._sum_sq = 0.0
            self._count = 0
            self._peak = 0
            self._fed = 0


def select_input_device(
    devices: list[dict[str, Any]],
    hostapis: list[dict[str, Any]],
    name: str,
    usable: Callable[[int], bool],
    default_index: int | None,
) -> tuple[int | None, str]:
    """Pick the input device: ``name`` is a case-insensitive substring ("" = system default).

    Among matches, the first one that ``usable(index)`` accepts at 16 kHz mono PCM16 wins (MME
    resamples; WASAPI shared mode usually refuses 16 kHz). Returns (index or None, description);
    None + "" means "no match".
    """

    def describe(i: int) -> str:
        d = devices[i]
        api = hostapis[d["hostapi"]]["name"] if 0 <= d.get("hostapi", -1) < len(hostapis) else "?"
        return f"{d['name']} [#{i}, {api}, native {int(d.get('default_samplerate') or 0)} Hz]"

    wanted = name.strip().lower()
    if not wanted:
        if default_index is not None and 0 <= default_index < len(devices):
            return default_index, describe(default_index) + " (system default)"
        return None, "system default"
    for i, d in enumerate(devices):
        if d.get("max_input_channels", 0) >= 1 and wanted in str(d["name"]).lower() and usable(i):
            return i, describe(i)
    return None, ""


def input_device_names(devices: list[dict[str, Any]]) -> list[str]:
    seen: list[str] = []
    for d in devices:
        if d.get("max_input_channels", 0) >= 1 and d["name"] not in seen:
            seen.append(str(d["name"]))
    return seen


# ---------------------------------------------------------------- stdin commands


def claim_stdin() -> Any:
    """Keep the command pipe for ``watch_stdin`` only; libraries get an empty stdin.

    A library ``input()`` (torch.hub's "trust this repository? (y/N)" prompt when the Silero
    VAD model is not installed) would otherwise block on the pipe and eat a PAUSE/QUIT as its
    answer. With devnull it gets EOF at once and fails loudly instead.
    """
    commands = sys.stdin
    sys.stdin = open(os.devnull, "r", encoding="utf-8")  # noqa: SIM115 - lives for the process
    return commands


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

    def __init__(self, emit: Callable[[dict[str, Any]], None], meter: AudioMeter | None = None) -> None:
        self.emit = emit
        self.meter = meter
        self.paused = False
        self.recording = False
        self.drop_current = False
        self.stopping = threading.Event()
        self._feed: Callable[[bytes], None] | None = None

    def attach(self, feed: Callable[[bytes], None]) -> None:
        self._feed = feed

    # mic thread
    def on_audio(self, chunk: bytes) -> bool:
        """Feed one PCM16 chunk unless paused. Returns True if it was fed.

        The meter sees every chunk, paused or not, so the log shows whether audio flows.
        """
        fed = not (self.paused or self.stopping.is_set() or self._feed is None)
        if fed:
            self._feed(chunk)  # type: ignore[misc]
        if self.meter is not None:
            self.meter.observe(chunk, fed)
        return fed

    # recorder callbacks
    def on_recording_start(self) -> None:
        self.recording = True
        self.drop_current = self.paused
        log("speech_start")
        self.emit({"type": "speech_start"})

    def on_recording_stop(self) -> None:
        self.recording = False
        log("speech_end")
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


class WarmupError(RuntimeError):
    """The recorder never became able to hear: it must not be announced as ready."""


def warm_up(recorder: Any, controller: Controller, *, timeout_s: float = WARMUP_TIMEOUT_S) -> bool:
    """Prove the recorder is listening before the mic opens. False = QUIT arrived meanwhile.

    ``AudioToTextRecorder()`` itself blocks until the model is loaded and has run once, but it
    only reacts to speech after ``text()`` has armed it on the transcribe thread. So: wait for
    that, then push silence through the live feed path and wait until the worker consumed it.
    """
    deadline = time.monotonic() + timeout_s
    while not recorder.start_recording_on_voice_activity:
        if controller.stopping.is_set():
            return False
        if time.monotonic() >= deadline:
            raise WarmupError("recorder was never armed")
        time.sleep(0.005)
    silence = bytes(BLOCK_FRAMES * 2)
    for _ in range(math.ceil(WARMUP_SILENCE_S * SAMPLE_RATE / BLOCK_FRAMES)):
        recorder.feed_audio(silence, original_sample_rate=SAMPLE_RATE)
    if not recorder.drain_audio_input(timeout=max(0.0, deadline - time.monotonic())):
        raise WarmupError("recorder did not consume the warm-up audio")
    return not controller.stopping.is_set()


def transcribe_loop(recorder: Any, controller: Controller) -> None:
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
        log(f"transcript: {len(text or '')} chars")  # never the text itself
        controller.on_text(text)


def run_recorder(
    controller: Controller,
    make_recorder: Callable[[], Any],
    open_mic: Callable[[], Any],
    *,
    started: float | None = None,
    warmup_timeout_s: float = WARMUP_TIMEOUT_S,
) -> int:
    """Load, warm up, open the mic, announce ``ready``, transcribe until QUIT.

    ``started`` (time.perf_counter) is when start-up began, for the elapsed time in the log.
    """
    began = time.perf_counter()
    started = began if started is None else started
    recorder = make_recorder()  # blocks until the model is loaded
    loaded = time.perf_counter()
    threading.Thread(target=transcribe_loop, args=(recorder, controller), name="stt-transcribe", daemon=True).start()
    try:
        if not warm_up(recorder, controller, timeout_s=warmup_timeout_s):
            _shutdown(recorder)
            return 0
    except WarmupError as exc:
        log(f"warm-up failed: {exc}")
        controller.emit({"type": "error", "error": "warmup_failed"})
        controller.stopping.set()
        _shutdown(recorder)
        return 5
    warmed = time.perf_counter()

    controller.attach(lambda chunk: recorder.feed_audio(chunk, original_sample_rate=SAMPLE_RATE))
    try:
        stream = open_mic()
    except Exception as exc:  # noqa: BLE001 - no mic / device busy
        controller.emit({"type": "error", "error": f"mic_unavailable:{type(exc).__name__}"})
        controller.stopping.set()
        _shutdown(recorder)
        return 3

    now = time.perf_counter()
    controller.emit({"type": "ready"})
    ms = [round(1000 * v) for v in (now - started, began - started, loaded - began, warmed - loaded, now - warmed)]
    log("ready in %d ms (imports %d, model %d, warm-up %d, mic %d)" % tuple(ms))

    controller.stopping.wait()
    log("stopping")
    try:
        stream.stop()
        stream.close()
    except Exception:  # noqa: BLE001
        pass
    _shutdown(recorder)
    return 0


def run_realtime(controller: Controller, args: argparse.Namespace) -> int:  # pragma: no cover - needs mic + model
    started = time.perf_counter()
    log("warming up model...")
    try:
        import sounddevice as sd
        from RealtimeSTT import AudioToTextRecorder
    except ImportError as exc:
        controller.emit({"type": "error", "error": f"missing_dependency:{exc.name}"})
        return 2

    devices = [dict(d) for d in sd.query_devices()]
    hostapis = [dict(h) for h in sd.query_hostapis()]

    def usable(index: int) -> bool:
        try:
            sd.check_input_settings(device=index, samplerate=SAMPLE_RATE, channels=1, dtype="int16")
        except Exception:  # noqa: BLE001
            return False
        return True

    default_in = sd.default.device[0] if sd.default.device[0] is not None and sd.default.device[0] >= 0 else None
    device, described = select_input_device(devices, hostapis, args.device, usable, default_in)
    names = input_device_names(devices)
    if args.device.strip() and device is None:
        log(f"no usable input device matches [stt] device_name={args.device!r}; inputs: {names}")
        controller.emit({"type": "error", "error": f"mic_not_found:{args.device}"})
        return 4
    log(f"mic device: {described} rate={SAMPLE_RATE} channels=1 dtype=int16 block={BLOCK_FRAMES}")
    if controller.meter is not None:
        controller.meter.silent_hint = f" Inputs: {names}"

    log(f"loading faster-whisper {args.model!r} (cpu, int8), silero_sensitivity={args.silero_sensitivity}")

    def make_recorder() -> Any:
        return AudioToTextRecorder(
            model=args.model,
            language=args.language,
            device="cpu",
            compute_type="int8",
            use_microphone=False,
            spinner=False,
            enable_realtime_transcription=False,
            post_speech_silence_duration=args.silence,
            silero_sensitivity=args.silero_sensitivity,
            on_recording_start=controller.on_recording_start,
            on_recording_stop=controller.on_recording_stop,
            no_log_file=True,
        )

    def on_block(indata: Any, frames: int, _time: Any, status: Any) -> None:
        if status:
            log(f"mic status {status}")
        controller.on_audio(bytes(indata))

    def open_mic() -> Any:
        stream = sd.RawInputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=BLOCK_FRAMES, callback=on_block,
            device=device,
        )
        stream.start()
        return stream

    return run_recorder(controller, make_recorder, open_mic, started=started)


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


def _console_commands(controller: Controller, commands: Any) -> None:  # pragma: no cover - manual runs only
    for line in commands:
        cmd = parse_command(line)
        if cmd:
            controller.command(cmd)
    controller.stopping.set()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="stt_service.py")
    parser.add_argument("--model", default="base.en")
    parser.add_argument("--language", default="en")
    parser.add_argument("--silence", type=float, default=0.6, help="post-speech silence (s) that ends an utterance")
    parser.add_argument("--device", default="", help='input device name substring ("" = system default)')
    parser.add_argument(
        "--silero-sensitivity", type=float, default=0.4, help="RealtimeSTT Silero VAD sensitivity 0..1 (higher = more)"
    )
    parser.add_argument("--list-devices", action="store_true", help="print input devices + live level, then exit")
    parser.add_argument("--fake", action="store_true", help="no model or mic: protocol checks only")
    return parser.parse_args(argv)


def list_devices() -> int:  # pragma: no cover - needs real audio devices
    """Print each input device and 1 s of its level at 16 kHz (nothing is saved)."""
    import sounddevice as sd

    hostapis = sd.query_hostapis()
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] < 1:
            continue
        api = hostapis[d["hostapi"]]["name"]
        try:
            data = sd.rec(SAMPLE_RATE, samplerate=SAMPLE_RATE, channels=1, dtype="int16", device=i, blocking=True)
            rms, peak = pcm16_level(data.tobytes())
            level = f"rms={rms:.5f} peak={peak}" + ("  (silent)" if peak <= SILENT_PEAK else "")
        except Exception as exc:  # noqa: BLE001
            level = f"cannot open at {SAMPLE_RATE} Hz ({type(exc).__name__})"
        print(f"#{i:<3} {api:<16} {d['name']}  {level}", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.list_devices:
        return list_devices()
    emitter = Emitter(claim_stdout())
    commands = claim_stdin()
    controller = Controller(emitter.emit, None if args.fake else AudioMeter())
    if commands.isatty():
        # Manual run from a console (not a pipe): a plain line reader is fine here.
        log("stdin is a console: type PAUSE / RESUME / QUIT")
        threading.Thread(
            target=_console_commands, args=(controller, commands), name="stt-console", daemon=True
        ).start()
    else:
        threading.Thread(
            target=watch_stdin,
            args=(commands, controller.command, controller.stopping.set),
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
