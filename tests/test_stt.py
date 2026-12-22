"""Local STT: the sidecar script (protocol only, no RealtimeSTT / mic), the server-side
SttSidecar manager with mocked subprocesses, and the orb server's voice flow, display
routing, orb states and half-duplex echo guard. Everything is offline."""

from __future__ import annotations

import asyncio
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import threading
from typing import Any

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
    assert cmd[2:] == [str(tmp_path / "s.py"), "--model", "small.en", "--language", "en", "--silence", "0.8"]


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
                                 input_source: str = "terminal") -> Any:
            await gate.wait()
            return await super().companion_turn(user_text, chat_id, image, input_source)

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
