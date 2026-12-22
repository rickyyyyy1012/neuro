"""Local STT: the sidecar script (protocol only, no RealtimeSTT / mic), the server-side
SttSidecar manager with mocked subprocesses, and the orb server's voice flow, display
routing, orb states and half-duplex echo guard. Everything is offline."""

from __future__ import annotations

import asyncio
import importlib.util
import math
import os
from pathlib import Path
import queue
import re
import struct
import subprocess
import sys
import threading
import time
from typing import Any
import wave

import aiohttp
import pytest

from core.config import AppConfig, OrbSection, SttSection, load_config
from core.orb_fakes import FakeBrain, FakeTTS
from core.companion_service import CompanionService, routing
from core.stt_sidecar import SttSidecar, parse_event, sidecar_command

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "stt" / "stt_service.py"


def _load_service() -> Any:
    spec = importlib.util.spec_from_file_location("stt_service_under_test", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


svc = _load_service()


# ================================================================ config


def test_stt_config_defaults_and_toml(tmp_path: Path) -> None:
    cfg = AppConfig()
    assert cfg.stt == SttSection()
    assert (cfg.stt.model, cfg.stt.language, cfg.stt.resume_delay_ms) == ("base.en", "en", 350)
    path = tmp_path / "config.toml"
    path.write_text('[stt]\nenabled = false\nmodel = "tiny.en"\nsilence_timeout_s = 0.9\n', encoding="utf-8")
    loaded = load_config(path).stt
    assert loaded.enabled is False and loaded.model == "tiny.en" and loaded.silence_timeout_s == 0.9
    assert loaded.python == "stt/.venv/Scripts/python.exe"
    assert load_config(ROOT / "config.toml").stt.pause_while_speaking is True


# ================================================================ sidecar script (no RealtimeSTT)


def test_service_does_not_import_realtimestt_at_module_level() -> None:
    assert "RealtimeSTT" not in sys.modules
    assert "sounddevice" not in sys.modules


def test_parse_command() -> None:
    assert svc.parse_command("pause\n") == "PAUSE"
    assert svc.parse_command(" RESUME ") == "RESUME"
    assert svc.parse_command("QUIT") == "QUIT"
    assert svc.parse_command("rm -rf") is None


def test_controller_feeds_only_while_unpaused() -> None:
    events: list[dict[str, Any]] = []
    fed: list[bytes] = []
    c = svc.Controller(events.append)
    c.attach(fed.append)
    assert c.on_audio(b"a") is True
    c.command("PAUSE")
    assert c.on_audio(b"tts-echo") is False  # the orb is talking: never fed
    c.command("RESUME")
    assert c.on_audio(b"b") is True
    assert fed == [b"a", b"b"]
    c.command("QUIT")
    assert c.stopping.is_set() and c.on_audio(b"c") is False


def test_controller_events_and_pause_drops_interrupted_utterance() -> None:
    events: list[dict[str, Any]] = []
    c = svc.Controller(events.append)
    c.on_recording_start()
    c.on_recording_stop()
    c.on_text("  hello there ")
    c.on_recording_start()
    c.command("PAUSE")  # cut short mid-utterance
    c.on_recording_stop()
    c.on_text("half a sentence")
    assert events == [
        {"type": "speech_start"},
        {"type": "speech_end"},
        {"type": "transcript", "text": "hello there"},
        {"type": "speech_start"},
        {"type": "speech_end"},
        {"type": "transcript", "text": ""},
    ]


def test_watch_stdin_reads_commands_then_eof() -> None:
    r, w = os.pipe()
    commands: list[str] = []
    eof = threading.Event()
    with os.fdopen(r, "rb", buffering=0) as reader:
        thread = threading.Thread(
            target=svc.watch_stdin, args=(reader, commands.append, eof.set), kwargs={"poll_s": 0.01}
        )
        thread.start()
        os.write(w, b"PAUSE\nbogus\nRESU")
        os.write(w, b"ME\n")
        os.close(w)  # the orb server died
        thread.join(5)
    assert not thread.is_alive()
    assert eof.is_set()
    assert commands == ["PAUSE", "RESUME"]


def _run_fake(stdin_data: bytes | None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--fake"],
        input=stdin_data,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=20,
        check=False,
    )


def test_fake_sidecar_quits_on_command() -> None:
    proc = _run_fake(b"PAUSE\nRESUME\nQUIT\n")
    assert proc.returncode == 0
    assert proc.stdout.decode().splitlines() == ['{"type": "ready"}']  # stdout is protocol only
    assert b"stt:" in proc.stderr  # logs go to stderr


def test_fake_sidecar_exits_on_stdin_eof() -> None:
    proc = _run_fake(b"")  # stdin closed immediately, like a dead orb server
    assert proc.returncode == 0
    assert proc.stdout.decode().splitlines() == ['{"type": "ready"}']


# ================================================================ sidecar warm-up (fake recorder)


class FakeRecorder:
    """RealtimeSTT stand-in with its start-up traps: the constructor blocks while the model
    loads, and speech is only noticed once ``text()`` (on another thread) has armed the VAD.
    Loud chunks are speech; the first quiet chunk after speech ends the utterance."""

    def __init__(self, order: list[str], controller: Any, *, arm_delay_s: float = 0.1, drains: bool = True) -> None:
        time.sleep(0.02)
        order.append("model loaded")
        self.order = order
        self.controller = controller
        self.arm_delay_s = arm_delay_s
        self.drains = drains
        self.start_recording_on_voice_activity = False
        self.recording = False
        self.chunks: list[bytes] = []
        self.done: queue.Queue[str] = queue.Queue()
        self.closed = threading.Event()

    def text(self) -> str:
        if not self.start_recording_on_voice_activity:
            time.sleep(self.arm_delay_s)
            self.order.append("armed")
            self.start_recording_on_voice_activity = True
        while not self.closed.is_set():
            try:
                return self.done.get(timeout=0.01)
            except queue.Empty:
                pass
        return ""

    def feed_audio(self, chunk: bytes, original_sample_rate: int) -> None:
        assert original_sample_rate == svc.SAMPLE_RATE
        self.chunks.append(chunk)
        loud = svc.pcm16_level(chunk)[1] > 1000
        if loud and not self.recording and self.start_recording_on_voice_activity:
            self.recording = True
            self.controller.on_recording_start()
        elif self.recording and not loud:
            self.recording = False
            self.controller.on_recording_stop()
            self.done.put("hello there")

    def drain_audio_input(self, timeout: float) -> bool:
        self.order.append("drained")
        return self.drains

    def shutdown(self) -> None:
        self.closed.set()


class FakeMic:
    def stop(self) -> None: ...

    def close(self) -> None: ...


def _speech_wav(path: Path) -> list[bytes]:
    """0.5 s of a loud tone + 0.2 s of silence, written and read back as 16 kHz mono blocks."""
    tone = [int(12000 * math.sin(2 * math.pi * 220 * i / 16000)) for i in range(8000)] + [0] * 3200
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(struct.pack(f"<{len(tone)}h", *tone))
    with wave.open(str(path), "rb") as w:
        pcm = w.readframes(w.getnframes())
    size = svc.BLOCK_FRAMES * 2
    return [pcm[i:i + size] for i in range(0, len(pcm), size)]


def test_first_utterance_right_after_ready_is_transcribed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    order: list[str] = []
    events: list[dict[str, Any]] = []
    speech = _speech_wav(tmp_path / "speech.wav")
    recorders: list[FakeRecorder] = []

    def emit(event: dict[str, Any]) -> None:
        events.append(event)
        order.append(event["type"])
        if event["type"] == "ready":  # speak at once, with no grace period
            for chunk in speech:
                assert controller.on_audio(chunk) is True
        elif event["type"] == "transcript":
            controller.command("QUIT")

    controller = svc.Controller(emit)

    def make() -> FakeRecorder:
        recorders.append(FakeRecorder(order, controller))
        return recorders[0]

    def open_mic() -> FakeMic:
        order.append("mic open")
        return FakeMic()

    guard = threading.Timer(10, controller.stopping.set)  # a dropped utterance fails, not hangs
    guard.start()
    try:
        assert svc.run_recorder(controller, make, open_mic) == 0
    finally:
        guard.cancel()

    assert events == [
        {"type": "ready"},
        {"type": "speech_start"},
        {"type": "speech_end"},
        {"type": "transcript", "text": "hello there"},
    ]
    assert order[:5] == ["model loaded", "armed", "drained", "mic open", "ready"]
    # ~2 s of silence went through the live feed path, in live-sized blocks, before the speech
    warm = recorders[0].chunks[: -len(speech)]
    assert set(warm) == {bytes(svc.BLOCK_FRAMES * 2)}
    assert 2.0 <= len(warm) * svc.BLOCK_FRAMES / svc.SAMPLE_RATE < 2.1
    err = capsys.readouterr().err
    assert re.search(r"stt: ready in \d+ ms \(imports \d+, model \d+, warm-up \d+, mic \d+\)", err)
    assert "hello there" not in err  # transcripts are never logged


@pytest.mark.parametrize("kwargs", [{"arm_delay_s": 1.0}, {"drains": False}])
def test_no_ready_when_the_recorder_never_warms_up(kwargs: dict[str, Any]) -> None:
    order: list[str] = []
    events: list[dict[str, Any]] = []
    controller = svc.Controller(events.append)

    def open_mic() -> FakeMic:
        raise AssertionError("the mic must stay closed")

    code = svc.run_recorder(
        controller, lambda: FakeRecorder(order, controller, **kwargs), open_mic, warmup_timeout_s=0.3
    )
    assert code == 5
    assert events == [{"type": "error", "error": "warmup_failed"}]


def test_quit_during_warm_up_never_opens_the_mic() -> None:
    order: list[str] = []
    events: list[dict[str, Any]] = []
    controller = svc.Controller(events.append)

    def make() -> FakeRecorder:
        controller.command("QUIT")
        return FakeRecorder(order, controller)

    def open_mic() -> FakeMic:
        raise AssertionError("the mic must stay closed")

    assert svc.run_recorder(controller, make, open_mic) == 0
    assert events == []


# ================================================================ SttSidecar (mocked subprocess)


class FakeStdin:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.closed = False

    def write(self, data: bytes) -> None:
        if self.closed:
            raise BrokenPipeError
        self.lines.append(data.decode().strip())

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class FakeProc:
    """asyncio.subprocess.Process stand-in. Exits when stdin closes (like the real sidecar)
    unless ``hang`` is set; ``crash()`` ends stdout with a non-zero exit."""

    def __init__(self, lines: list[bytes] | None = None, *, hang: bool = False) -> None:
        self.stdin = FakeStdin()
        self.stdout = asyncio.StreamReader()
        for line in lines or []:
            self.stdout.feed_data(line)
        self.returncode: int | None = None
        self.hang = hang
        self.killed = False
        self._exited = asyncio.Event()

    def _exit(self, code: int) -> None:
        if self.returncode is None:
            self.returncode = code
            self.stdout.feed_eof()
            self._exited.set()

    def crash(self, code: int = 3) -> None:
        self._exit(code)

    async def wait(self) -> int:
        while self.returncode is None:
            if self.stdin.closed and not self.hang:
                self._exit(0)
                break
            try:
                await asyncio.wait_for(self._exited.wait(), 0.01)
            except asyncio.TimeoutError:
                pass
        return int(self.returncode)

    def kill(self) -> None:
        self.killed = True
        self._exit(-9)


def _venv(tmp_path: Path) -> AppConfig:
    python = tmp_path / "stt" / ".venv" / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"")
    return AppConfig(stt=SttSection(python=str(python)))


class Spawner:
    def __init__(self, proc: FakeProc) -> None:
        self.proc = proc
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    async def __call__(self, *args: Any, **kwargs: Any) -> FakeProc:
        self.calls.append((args, kwargs))
        return self.proc


def test_parse_event() -> None:
    assert parse_event(b'{"type":"ready"}\n') == {"type": "ready"}
    assert parse_event('{"type":"transcript","text":null}') == {"type": "transcript", "text": ""}
    assert parse_event(b"Downloading model...\n") is None
    assert parse_event(b'{"type":"weird"}') is None
    assert parse_event(b"") is None


def test_sidecar_command_uses_config(tmp_path: Path) -> None:
    cfg = AppConfig(stt=SttSection(model="small.en", language="en", silence_timeout_s=0.8))
    cmd = sidecar_command(cfg, root=tmp_path, script=tmp_path / "s.py")
    assert cmd[0] == str(tmp_path / "stt/.venv/Scripts/python.exe")
    assert cmd[2:] == [
        str(tmp_path / "s.py"), "--model", "small.en", "--language", "en", "--silence", "0.8",
        "--device", "", "--silero-sensitivity", "0.4",
    ]
    cfg.stt.device_name = "High Definition"
    cfg.stt.silero_sensitivity = 0.6
    cmd = sidecar_command(cfg, root=tmp_path, script=tmp_path / "s.py")
    assert cmd[-4:] == ["--device", "High Definition", "--silero-sensitivity", "0.6"]


async def test_missing_venv_disables_voice_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    spawner = Spawner(FakeProc())
    stt = SttSidecar(AppConfig(), root=tmp_path, spawn=spawner)

    async def on_event(event: dict[str, Any]) -> None:
        raise AssertionError("no events without a sidecar")

    assert await stt.start(on_event) is False
    assert spawner.calls == [] and not stt.running
    assert "STT disabled" in capsys.readouterr().err and "setup.ps1" in (stt.disabled_reason or "")
    await stt.stop()  # harmless


async def test_disabled_in_config_never_spawns(tmp_path: Path) -> None:
    cfg = _venv(tmp_path)
    cfg.stt.enabled = False
    spawner = Spawner(FakeProc())
    stt = SttSidecar(cfg, root=tmp_path, script=SCRIPT, spawn=spawner)
    assert await stt.start(lambda e: asyncio.sleep(0)) is False
    assert spawner.calls == []


async def test_sidecar_start_relays_events_pause_resume_and_stop(tmp_path: Path) -> None:
    proc = FakeProc([b'{"type":"ready"}\n', b"noise from a library\n", b'{"type":"speech_start"}\n'])
    spawner = Spawner(proc)
    stt = SttSidecar(_venv(tmp_path), root=tmp_path, script=SCRIPT, spawn=spawner)
    events: list[dict[str, Any]] = []

    async def on_event(event: dict[str, Any]) -> None:
        events.append(event)

    assert await stt.start(on_event) is True
    args, kwargs = spawner.calls[0]
    assert args[0].endswith("python.exe") and "--model" in args
    assert kwargs["stdin"] == asyncio.subprocess.PIPE and kwargs["stdout"] == asyncio.subprocess.PIPE
    await asyncio.sleep(0.05)
    assert events == [{"type": "ready"}, {"type": "speech_start"}]
    assert stt.running
    assert await stt.pause() and stt.paused
    assert await stt.resume() and not stt.paused
    await stt.stop()
    assert proc.stdin.lines == ["PAUSE", "RESUME", "QUIT"]
    assert proc.stdin.closed and proc.returncode == 0 and not proc.killed
    assert {"type": "exited", "code": 0} not in events  # a requested stop is not a crash


async def test_sidecar_killed_if_it_ignores_quit(tmp_path: Path) -> None:
    proc = FakeProc(hang=True)
    stt = SttSidecar(_venv(tmp_path), root=tmp_path, script=SCRIPT, spawn=Spawner(proc), stop_timeout_s=0.1)
    assert await stt.start(lambda e: asyncio.sleep(0))
    await stt.stop()
    assert proc.killed


async def test_sidecar_crash_reports_exited_and_disables(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    proc = FakeProc([b'{"type":"ready"}\n'])
    stt = SttSidecar(_venv(tmp_path), root=tmp_path, script=SCRIPT, spawn=Spawner(proc))
    events: list[dict[str, Any]] = []

    async def on_event(event: dict[str, Any]) -> None:
        events.append(event)

    await stt.start(on_event)
    await asyncio.sleep(0.02)
    proc.crash(3)
    for _ in range(100):
        if events and events[-1]["type"] == "exited":
            break
        await asyncio.sleep(0.01)
    assert events == [{"type": "ready"}, {"type": "exited", "code": 3}]
    assert not stt.running and await stt.pause() is False  # writes to a dead sidecar are no-ops
    assert "exited unexpectedly" in capsys.readouterr().err
    await stt.stop()


async def test_spawn_failure_disables_voice(tmp_path: Path) -> None:
    async def boom(*args: Any, **kwargs: Any) -> Any:
        raise FileNotFoundError("python.exe")

    stt = SttSidecar(_venv(tmp_path), root=tmp_path, script=SCRIPT, spawn=boom)
    assert await stt.start(lambda e: asyncio.sleep(0)) is False
    assert "spawn failed" in (stt.disabled_reason or "")


# ================================================================ server: routing + voice flow


class FakeStt:
    """Server-facing STT stand-in; the test pushes sidecar events with ``server.on_stt_event``."""

    def __init__(self) -> None:
        self.paused = False
        self.alive = True
        self.log: list[str] = []
        self.started = False
        self.stopped = False

    @property
    def running(self) -> bool:
        return self.alive

    async def start(self, on_event: Any) -> bool:
        self.started = True
        return True

    async def pause(self) -> bool:
        self.paused = True
        self.log.append("PAUSE")
        return True

    async def resume(self) -> bool:
        self.paused = False
        self.log.append("RESUME")
        return True

    async def stop(self) -> None:
        self.stopped = True


def test_routing_rules() -> None:
    assert routing("terminal") == {"input_source": "terminal", "display": "terminal", "speak": True}
    assert routing("voice") == {"input_source": "voice", "display": "both", "speak": True}
    for source in ("screenshot", "proactive", "discord"):
        assert routing(source) == {"input_source": source, "display": "all", "speak": True}
    assert routing("discord-reaction") == {"input_source": "discord-reaction", "display": "all", "speak": False}
    assert routing("nonsense")["input_source"] == "terminal"


async def _server(**kw: Any) -> tuple[CompanionService, str, FakeStt, FakeBrain]:
    stt = kw.pop("stt", FakeStt())
    brain = kw.pop("brain", FakeBrain())
    config = kw.pop("config", AppConfig())
    server = CompanionService(config, brain, kw.pop("tts", FakeTTS()), stt=stt, **kw)
    port = await server.start(port=0, background=False)
    return server, f"http://127.0.0.1:{port}", stt, brain


async def _recv(ws: Any, kind: str) -> dict[str, Any]:
    while True:
        ev = await ws.receive_json(timeout=5)
        if ev.get("type") == kind:
            return ev


async def _drain(ws: Any, timeout: float = 0.1) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    while True:
        try:
            out.append(await ws.receive_json(timeout=timeout))
        except asyncio.TimeoutError:
            return out


async def _until(predicate: Any, timeout: float = 3.0) -> None:
    async def loop() -> None:
        while not predicate():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(loop(), timeout)


async def test_server_starts_and_stops_sidecar() -> None:
    server, _base, stt, _brain = await _server()
    assert stt.started and server.orb_state == "idle"  # not listening until "ready"
    await server.stop()
    assert stt.stopped


async def test_voice_turn_full_state_cycle_and_echo_guard() -> None:
    cfg = AppConfig()
    cfg.stt.resume_delay_ms = 50
    server, base, stt, brain = await _server(config=cfg)
    try:
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"{base}/ws", params={"token": server.token}) as orb, \
                s.ws_connect(f"{base}/ws", params={"token": server.token, "client": "terminal"}) as term:
            await term.send_json({"type": "active_chat", "chat_id": "2026-12-21-0900"})
            await server.on_stt_event({"type": "ready"})
            assert (await _recv(orb, "orb_state"))["state"] == "listening"
            await server.on_stt_event({"type": "speech_start"})
            assert (await _recv(orb, "orb_state"))["state"] == "hearing"
            await server.on_stt_event({"type": "speech_end"})
            await server.on_stt_event({"type": "transcript", "text": "what's up"})

            seen = [await orb.receive_json(timeout=5) for _ in range(4)]
            assert [e["type"] for e in seen] == ["orb_state", "voice_transcript", "reply", "orb_state"]
            assert seen[0]["state"] == "thinking"
            assert seen[1] == {"type": "voice_transcript", "text": "what's up", "input_source": "voice"}
            reply = seen[2]
            assert reply["reply"] == "you said: what's up"
            assert (reply["input_source"], reply["display"], reply["speak"]) == ("voice", "both", True)
            assert reply["user_text"] == "what's up" and reply["request_id"] is None
            assert seen[3]["state"] == "speaking"
            assert stt.paused and stt.log == ["PAUSE"]  # paused before playback begins
            assert brain.chat_kwargs == [{"chat_id": "2026-12-21-0900", "input_source": "voice"}]

            # the terminal gets the transcript and the reply too
            assert (await _recv(term, "voice_transcript"))["text"] == "what's up"
            assert (await _recv(term, "reply"))["id"] == reply["id"]

            await orb.send_json({"type": "playback_started", "id": reply["id"]})
            await _until(lambda: server._playback_started)  # noqa: SLF001
            assert stt.paused
            await orb.send_json({"type": "playback_ended", "id": reply["id"]})
            await asyncio.sleep(0.02)
            assert stt.paused  # resume waits resume_delay_ms
            assert (await _recv(orb, "orb_state"))["state"] == "listening"
            assert not stt.paused and stt.log == ["PAUSE", "RESUME"]
    finally:
        await server.stop()


async def test_transcript_ignored_while_chat_in_flight() -> None:
    gate = asyncio.Event()

    class SlowBrain(FakeBrain):
        async def companion_turn(self, user_text: str, chat_id: Any = None, image: Any = None,
                                 input_source: str = "terminal", reply_to: Any = None, speaker: Any = None) -> Any:
            await gate.wait()
            return await super().companion_turn(user_text, chat_id, image, input_source, reply_to, speaker)

    server, base, stt, brain = await _server(brain=SlowBrain())
    try:
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"{base}/ws", params={"token": server.token, "client": "terminal"}) as term:
            await server.on_stt_event({"type": "ready"})
            await term.send_json({"type": "chat", "text": "typed", "request_id": "r1"})
            await _until(lambda: server._busy.locked())  # noqa: SLF001
            await server.on_stt_event({"type": "speech_start"})
            assert server.orb_state == "listening"  # no hearing while a chat runs
            assert await server.voice_turn("spoken") is None
            gate.set()
            reply = await _recv(term, "reply")
            assert reply["user_text"] == "typed"
            assert [k["input_source"] for k in brain.chat_kwargs] == ["terminal"]
            assert not [e for e in await _drain(term) if e.get("type") == "voice_transcript"]
    finally:
        await server.stop()


async def test_terminal_chat_display_terminal_and_no_hearing_or_thinking() -> None:
    server, base, stt, brain = await _server()
    try:
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"{base}/ws", params={"token": server.token}) as orb, \
                s.ws_connect(f"{base}/ws", params={"token": server.token, "client": "terminal"}) as term:
            await server.on_stt_event({"type": "ready"})
            await _recv(orb, "orb_state")
            await term.send_json({"type": "chat", "text": "typed", "chat_id": "c9", "request_id": "r1"})
            events = [await orb.receive_json(timeout=5) for _ in range(2)]
            assert events[0]["type"] == "reply"
            assert (events[0]["input_source"], events[0]["display"], events[0]["speak"]) == (
                "terminal", "terminal", True,
            )
            assert events[1] == {"type": "orb_state", "state": "speaking"}  # it may speak
            states = [e["state"] for e in await _drain(orb) if e.get("type") == "orb_state"]
            assert "hearing" not in states and "thinking" not in states
            assert brain.chat_kwargs == [{"chat_id": "c9", "input_source": "terminal"}]
            assert server._active_chat_id == "c9"  # noqa: SLF001
            assert stt.paused  # its TTS is still guarded
    finally:
        await server.stop()


async def test_playback_never_starts_resumes_after_timeout() -> None:
    server, base, stt, _brain = await _server(playback_start_timeout_s=0.1)
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}) as orb:
            await server.on_stt_event({"type": "ready"})
            await server.voice_turn("hello")
            assert stt.paused and server.orb_state == "speaking"
            await _until(lambda: server.orb_state == "listening", 2)
            assert not stt.paused and stt.log == ["PAUSE", "RESUME"]
            assert orb is not None
    finally:
        await server.stop()


async def test_playback_timer_held_while_tts_synthesizes() -> None:
    gate = asyncio.Event()
    server, base, stt, _brain = await _server(tts=FakeTTS(gate=gate), playback_start_timeout_s=0.1)
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}):
            await server.on_stt_event({"type": "ready"})
            event = await server.voice_turn("hello")
            assert event is not None
            fetch = asyncio.create_task(s.get(f"{base}/tts/{event['id']}", params={"token": server.token}))
            await _until(lambda: server.tts.started.is_set())
            await asyncio.sleep(0.3)  # > timeout: Fish is slow, but the mic stays paused
            assert stt.paused and server.orb_state == "speaking"
            gate.set()
            resp = await fetch
            assert resp.status == 200
            resp.release()
            await _until(lambda: not stt.paused, 2)  # re-armed after the audio was served
    finally:
        await server.stop()


async def test_muted_does_not_pause_stt() -> None:
    cfg = AppConfig(orb=OrbSection(muted=True))
    server, base, stt, _brain = await _server(config=cfg)
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}):
            await server.on_stt_event({"type": "ready"})
            event = await server.voice_turn("hi")
            assert event is not None and event["speak"] is True
            assert stt.log == [] and server.orb_state == "listening"
    finally:
        await server.stop()


async def test_stale_playback_ended_is_ignored() -> None:
    cfg = AppConfig()
    cfg.stt.resume_delay_ms = 0
    server, base, stt, _brain = await _server(config=cfg)
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}):
            await server.on_stt_event({"type": "ready"})
            first = await server.voice_turn("one")
            second = await server.voice_turn("two")
            assert first and second
            await server.on_playback_ended(first["id"])  # interrupted old reply
            await asyncio.sleep(0.05)
            assert stt.paused and server.orb_state == "speaking"
            await server.on_playback_started(second["id"])
            await server.on_playback_ended(second["id"])
            await _until(lambda: not stt.paused)
            assert server.orb_state == "listening"
    finally:
        await server.stop()


async def test_empty_transcript_returns_to_listening_and_sidecar_crash_goes_idle() -> None:
    server, base, stt, brain = await _server()
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}) as orb:
            await server.on_stt_event({"type": "ready"})
            await server.on_stt_event({"type": "speech_start"})
            await server.on_stt_event({"type": "transcript", "text": "  "})
            assert server.orb_state == "listening" and brain.calls == []
            await server.on_stt_event({"type": "error", "error": "mic_unavailable:PortAudioError"})
            stt.alive = False
            await server.on_stt_event({"type": "exited", "code": 3})
            assert server.orb_state == "idle"
            states = [e["state"] for e in await _drain(orb) if e.get("type") == "orb_state"]
            assert states == ["listening", "hearing", "listening", "idle"]
            # the orb keeps working without voice
            await orb.send_json({"type": "chat", "text": "still here"})
            assert (await _recv(orb, "reply"))["reply"] == "you said: still here"
    finally:
        await server.stop()


async def test_voice_brain_error_is_broadcast_and_state_recovers() -> None:
    class Broken(FakeBrain):
        async def companion_turn(self, *a: Any, **k: Any) -> Any:
            raise RuntimeError("model down")

    server, base, stt, _brain = await _server(brain=Broken())
    try:
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"{base}/ws", params={"token": server.token, "client": "terminal"}) as term:
            await server.on_stt_event({"type": "ready"})
            assert await server.voice_turn("hello") is None
            err = await _recv(term, "error")
            assert err == {"type": "error", "error": "RuntimeError", "input_source": "voice"}
            assert server.orb_state == "listening" and not stt.paused
    finally:
        await server.stop()


async def test_late_renderer_gets_current_state() -> None:
    server, base, _stt, _brain = await _server()
    try:
        await server.on_stt_event({"type": "ready"})
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}) as orb:
            assert await orb.receive_json(timeout=5) == {"type": "orb_state", "state": "listening"}
    finally:
        await server.stop()


STUB = '''
import json, sys
print(json.dumps({"type": "ready"}), flush=True)
print("library chatter on stdout", flush=True)
print(json.dumps({"type": "transcript", "text": "hi from stub"}), flush=True)
with open(sys.argv[-1], "w") as log:
    for line in sys.stdin:
        log.write(line)
        log.flush()
        if line.strip() == "QUIT":
            break
'''


async def test_real_subprocess_roundtrip_and_stdin_eof(tmp_path: Path) -> None:
    """A real child process (stub sidecar, no mic/model): events in, commands out, clean exit."""
    script = tmp_path / "stub_stt.py"
    script.write_text(STUB, encoding="utf-8")
    log = tmp_path / "commands.txt"
    cfg = AppConfig(stt=SttSection(python=sys.executable))

    class StubSidecar(SttSidecar):
        def unavailable_reason(self) -> str | None:
            return None

    stt = StubSidecar(cfg, root=tmp_path, script=script)
    events: list[dict[str, Any]] = []

    async def on_event(event: dict[str, Any]) -> None:
        events.append(event)

    import core.stt_sidecar as mod

    original = mod.sidecar_command
    mod.sidecar_command = lambda config, root, script: [sys.executable, "-u", str(script), str(log)]
    try:
        assert await stt.start(on_event)
        await _until(lambda: len(events) == 2, 10)
        assert events == [{"type": "ready"}, {"type": "transcript", "text": "hi from stub"}]
        assert await stt.pause() and await stt.resume()
        await stt.stop()
    finally:
        mod.sidecar_command = original
    assert stt.proc is None
    assert log.read_text().split() == ["PAUSE", "RESUME", "QUIT"]



# ================================================================ Bug 1: silent mic / VAD diagnostics


def test_stt_config_device_and_sensitivity(tmp_path: Path) -> None:
    assert (AppConfig().stt.device_name, AppConfig().stt.silero_sensitivity) == ("", 0.4)
    path = tmp_path / "config.toml"
    path.write_text('[stt]\ndevice_name = "High Definition"\nsilero_sensitivity = 0.6\n', encoding="utf-8")
    loaded = load_config(path).stt
    assert loaded.device_name == "High Definition" and loaded.silero_sensitivity == 0.6


def test_pcm16_level() -> None:
    import struct

    assert svc.pcm16_level(b"") == (0.0, 0)
    assert svc.pcm16_level(b"\0\0" * 512) == (0.0, 0)
    rms, peak = svc.pcm16_level(struct.pack("<4h", 16384, -16384, 16384, -16384))
    assert peak == 16384 and abs(rms - 0.5) < 1e-6


# The user's machine: MME truncates names to 31 chars; WASAPI refuses 16 kHz.
DEVICES = [
    {"name": "Microsoft Sound Mapper - Input", "max_input_channels": 2, "hostapi": 0, "default_samplerate": 44100},
    {"name": "Headset Microphone (Oculus Virt", "max_input_channels": 1, "hostapi": 0, "default_samplerate": 44100},
    {"name": "Microphone (High Definition Aud", "max_input_channels": 2, "hostapi": 0, "default_samplerate": 44100},
    {"name": "Speakers (Realtek)", "max_input_channels": 0, "hostapi": 0, "default_samplerate": 48000},
    {"name": "Microphone (High Definition Audio Device)", "max_input_channels": 2, "hostapi": 1,
     "default_samplerate": 48000},
]
HOSTAPIS = [{"name": "MME"}, {"name": "Windows WASAPI"}]


def test_select_input_device_default_and_by_name() -> None:
    usable = lambda i: DEVICES[i]["hostapi"] == 0  # noqa: E731 - WASAPI cannot open 16 kHz
    index, desc = svc.select_input_device(DEVICES, HOSTAPIS, "", usable, 1)
    assert index == 1 and "Oculus" in desc and "system default" in desc
    index, desc = svc.select_input_device(DEVICES, HOSTAPIS, "high definition", usable, 1)
    assert index == 2 and "MME" in desc
    # the full name only matches the WASAPI entry, which is unusable at 16 kHz -> no match
    assert svc.select_input_device(DEVICES, HOSTAPIS, "High Definition Audio Device", usable, 1) == (None, "")
    assert svc.select_input_device(DEVICES, HOSTAPIS, "speakers", lambda i: True, 1) == (None, "")  # output only
    assert "Speakers (Realtek)" not in svc.input_device_names(DEVICES)


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_audio_meter_logs_first_feed_rms_and_digital_silence() -> None:
    lines: list[str] = []
    clock = FakeClock()
    meter = svc.AudioMeter(lines.append, every_s=5.0, silent_after_s=8.0, clock=clock, silent_hint=" Inputs: [x]")
    silence = b"\0\0" * 512
    for _ in range(int(12 / 0.032)):
        meter.observe(silence, fed=True)
        clock.t += 0.032
    assert lines[0] == "feed_audio called: 1024 bytes"
    assert any(line.startswith("RMS=0.00000 peak=0 fed_chunks=") for line in lines)
    warnings = [line for line in lines if line.startswith("WARNING mic delivers digital silence")]
    assert len(warnings) == 1 and "device_name" in warnings[0] and "Inputs: [x]" in warnings[0]


def test_audio_meter_no_silence_warning_for_a_live_mic() -> None:
    import struct

    lines: list[str] = []
    clock = FakeClock()
    meter = svc.AudioMeter(lines.append, every_s=5.0, silent_after_s=8.0, clock=clock)
    noise = struct.pack("<512h", *([80, -80] * 256))  # a real mic's noise floor (peak ~80)
    for _ in range(400):
        meter.observe(noise, fed=False)  # paused: metered, not fed
        clock.t += 0.032
    assert not any("WARNING" in line for line in lines)
    assert not any(line.startswith("feed_audio called") for line in lines)
    assert any(line.startswith("RMS=0.00244 peak=80 fed_chunks=0") for line in lines)


class EnergyVadRecorder:
    """Stands in for AudioToTextRecorder(use_microphone=False): a simple energy VAD over the
    chunks fed with feed_audio, firing the same callbacks RealtimeSTT fires."""

    def __init__(self, on_recording_start: Any, on_recording_stop: Any, threshold: float = 0.02,
                 silence_chunks: int = 19) -> None:
        self.on_start, self.on_stop = on_recording_start, on_recording_stop
        self.threshold, self.silence_chunks = threshold, silence_chunks
        self.recording = False
        self.quiet = 0
        self.fed_bytes = 0

    def feed_audio(self, chunk: bytes, original_sample_rate: int = 16000) -> None:
        assert original_sample_rate == 16000 and len(chunk) == 1024  # 512 samples, PCM16 mono
        self.fed_bytes += len(chunk)
        rms, _peak = svc.pcm16_level(chunk)
        if rms >= self.threshold:
            self.quiet = 0
            if not self.recording:
                self.recording = True
                self.on_start()
        elif self.recording:
            self.quiet += 1
            if self.quiet >= self.silence_chunks:  # ~0.6 s of 32 ms blocks
                self.recording = False
                self.on_stop()


def test_mock_mic_feed_reaches_vad_and_fires_speech_events() -> None:
    import math
    import struct

    events: list[dict[str, Any]] = []
    lines: list[str] = []
    c = svc.Controller(events.append, svc.AudioMeter(lines.append))
    rec = EnergyVadRecorder(c.on_recording_start, c.on_recording_stop)
    c.attach(lambda chunk: rec.feed_audio(chunk, original_sample_rate=svc.SAMPLE_RATE))
    silence = b"\0\0" * svc.BLOCK_FRAMES
    voice = struct.pack(
        f"<{svc.BLOCK_FRAMES}h", *(int(8000 * math.sin(2 * math.pi * 220 * n / 16000)) for n in range(512))
    )
    for chunk in [silence] * 10 + [voice] * 30 + [silence] * 25:
        c.on_audio(chunk)
    assert [e["type"] for e in events] == ["speech_start", "speech_end"]
    assert lines[0] == "feed_audio called: 1024 bytes"

    # paused: the same voice never reaches the VAD (half-duplex)
    c.command("PAUSE")
    before = rec.fed_bytes
    for chunk in [voice] * 30:
        c.on_audio(chunk)
    assert rec.fed_bytes == before and [e["type"] for e in events] == ["speech_start", "speech_end"]


CLAIM_STDIN = """
import importlib.util, sys
spec = importlib.util.spec_from_file_location("svc", sys.argv[1])
svc = importlib.util.module_from_spec(spec); spec.loader.exec_module(svc)
commands = svc.claim_stdin()
try:
    input("Do you trust this repository? (y/N)")
    print("LIBRARY READ THE PIPE")
except EOFError:
    print("library input: EOF")
print("command:", commands.readline().strip())
"""


def test_library_input_cannot_eat_sidecar_commands(tmp_path: Path) -> None:
    """Regression: torch.hub's trust prompt read PAUSE from the command pipe and crashed VAD init."""
    script = tmp_path / "claim.py"
    script.write_text(CLAIM_STDIN, encoding="utf-8")
    out = subprocess.run(
        [sys.executable, str(script), str(SCRIPT)], input=b"PAUSE\n", capture_output=True, timeout=20, check=True
    ).stdout.decode()
    assert "library input: EOF" in out and "command: PAUSE" in out and "LIBRARY READ" not in out


def test_requirements_bundle_silero_vad_model() -> None:
    reqs = (ROOT / "stt" / "requirements.txt").read_text(encoding="utf-8")
    assert any(line.startswith("silero-vad") for line in reqs.splitlines())


async def test_sidecar_stderr_goes_to_stt_log(tmp_path: Path) -> None:
    spawner = Spawner(FakeProc())
    cfg = _venv(tmp_path)
    cfg.paths.logs_dir = "logs"
    stt = SttSidecar(cfg, root=tmp_path, script=SCRIPT, spawn=spawner)
    assert await stt.start(lambda e: asyncio.sleep(0))
    stderr = spawner.calls[0][1]["stderr"]
    assert Path(stderr.name) == tmp_path / "logs" / "stt.log" and not stderr.closed
    await stt.stop()
    assert stderr.closed


async def test_missing_venv_is_noted_in_stt_log(tmp_path: Path) -> None:
    stt = SttSidecar(AppConfig(), root=tmp_path, spawn=Spawner(FakeProc()))
    assert await stt.start(lambda e: asyncio.sleep(0)) is False
    assert "STT disabled: no STT venv" in (tmp_path / "logs" / "stt.log").read_text(encoding="utf-8")


# ================================================================ Bug 2: thinking only for voice


async def test_terminal_chat_never_emits_thinking_but_voice_does() -> None:
    server, base, _stt, _brain = await _server()
    try:
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"{base}/ws", params={"token": server.token}) as orb, \
                s.ws_connect(f"{base}/ws", params={"token": server.token, "client": "terminal"}) as term:
            await server.on_stt_event({"type": "ready"})
            await term.send_json({"type": "chat", "text": "typed", "request_id": "r1"})
            await _recv(orb, "reply")
            typed_states = [e["state"] for e in await _drain(orb, 0.3) if e.get("type") == "orb_state"]
            assert "thinking" not in typed_states and "hearing" not in typed_states
            await server._end_speaking()  # noqa: SLF001 - playback finished

            await server.on_stt_event({"type": "transcript", "text": "spoken"})
            await _recv(orb, "reply")
            assert server.orb_state == "speaking"
    finally:
        await server.stop()

    # replay with a recorder on the broadcast to see the voice turn's full sequence
    server, base, _stt, _brain = await _server()
    seen: list[str] = []
    original = server._broadcast  # noqa: SLF001

    async def record(event: dict[str, Any]) -> None:
        if event.get("type") == "orb_state":
            seen.append(event["state"])
        await original(event)

    server._broadcast = record  # type: ignore[method-assign]  # noqa: SLF001
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}):
            await server.on_stt_event({"type": "ready"})
            await server.voice_turn("spoken")
            assert seen == ["listening", "thinking", "speaking"]
    finally:
        await server.stop()


# --------------------------------------------------- the bot is in a call

IN_CALL = {"type": "voice_state", "in_voice": True, "muted": False, "channel_id": 77}
NOT_IN_CALL = {"type": "voice_state", "in_voice": False, "muted": False, "channel_id": None}


async def test_the_mic_is_paused_while_the_bot_is_in_a_call() -> None:
    server, base, stt, _ = await _server(config=AppConfig(stt=SttSection(resume_delay_ms=10)))
    url = f"{base}/ws?token={server.token}"
    try:
        async with aiohttp.ClientSession() as s:
            await server.on_stt_event({"type": "ready"})
            async with s.ws_connect(url) as orb, s.ws_connect(url + "&client=discord") as bot, \
                    s.ws_connect(url + "&client=terminal") as term:
                async def terminal_reply() -> str:
                    """Always spoken by the orb, also during a call."""
                    await term.send_json({"type": "chat", "text": "hi"})
                    return (await _recv(orb, "reply"))["id"]

                await server.on_stt_event({"type": "speech_start"})
                await bot.send_json(IN_CALL)
                await _until(lambda: stt.log == ["PAUSE"])
                assert server.stt_paused_by_voice
                await _until(lambda: server.orb_state == "listening")  # the pause dropped what was being said
                await bot.send_json({**IN_CALL, "muted": True})
                await _until(lambda: server.bot_voice_muted)

                reply_id = await terminal_reply()
                await orb.send_json({"type": "playback_started", "id": reply_id})
                await orb.send_json({"type": "playback_ended", "id": reply_id})
                await _until(lambda: server._speaking_id is None)  # noqa: SLF001
                assert stt.log == ["PAUSE"] and stt.paused  # the echo guard had nothing to do

                await bot.send_json(NOT_IN_CALL)
                await _until(lambda: stt.log == ["PAUSE", "RESUME"])
                assert not server.stt_paused_by_voice

                reply_id = await terminal_reply()
                await _until(lambda: stt.log[2:] == ["PAUSE"])
                await orb.send_json({"type": "playback_started", "id": reply_id})
                await orb.send_json({"type": "playback_ended", "id": reply_id})
                await _until(lambda: stt.log[2:] == ["PAUSE", "RESUME"])
    finally:
        await server.stop()


async def test_a_call_that_ends_while_the_orb_speaks_does_not_open_the_mic_early() -> None:
    server, base, stt, _ = await _server(config=AppConfig(stt=SttSection(resume_delay_ms=10)))
    url = f"{base}/ws?token={server.token}"
    try:
        async with aiohttp.ClientSession() as s:
            await server.on_stt_event({"type": "ready"})
            async with s.ws_connect(url) as orb, s.ws_connect(url + "&client=terminal") as term:
                bot = await s.ws_connect(url + "&client=discord")
                await bot.send_json(IN_CALL)
                await _until(lambda: stt.paused)
                await term.send_json({"type": "chat", "text": "hi"})
                reply_id = (await _recv(orb, "reply"))["id"]
                await orb.send_json({"type": "playback_started", "id": reply_id})
                await _until(lambda: server._playback_started)  # noqa: SLF001
                await bot.close()  # the bot went away without saying so
                await _until(lambda: not server.stt_paused_by_voice)
                assert stt.log == ["PAUSE"]
                await orb.send_json({"type": "playback_ended", "id": reply_id})
                await _until(lambda: stt.log == ["PAUSE", "RESUME"])
    finally:
        await server.stop()


async def test_a_mic_that_starts_during_a_call_is_paused() -> None:
    server, base, stt, _ = await _server()
    url = f"{base}/ws?token={server.token}"
    stt.alive = False  # no orb yet
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(url + "&client=discord") as bot:
            await bot.send_json(IN_CALL)
            await _until(lambda: server.stt_paused_by_voice)
            assert stt.log == []
            stt.alive = True
            await server.on_stt_event({"type": "ready"})
            assert stt.log == ["PAUSE"] and server.orb_state == "listening"
    finally:
        await server.stop()
