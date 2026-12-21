"""Phase 4: proactive scheduler, activity feed, screen check-in, orphan watchdog, orb settings.

All offline: FakeBrain/FakeTTS, a fake clock, stub quota guards. No wall-clock waiting except
the short subprocess test for the parent-pipe watchdog.
"""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import random
import subprocess
import sys
import tomllib

import aiohttp
import pytest

from core.config import (
    AppConfig,
    CompanionSection,
    IdleSection,
    OrbSection,
    PathsSection,
    load_config,
    save_config,
    save_section,
)
from core.idle import SEEDS, IdleController
from core.orb_fakes import FakeBrain, FakeTTS
from core.orb_server import OrbServer, watch_parent_pipe
from core.quota import QuotaGuard
from core.telemetry import log_request


class Clock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


class StubQuota:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.calls = 0

    def can_proactive(self, now: object = None) -> bool:
        self.calls += 1
        return self.ok


class PickRng(random.Random):
    """Seeded rng whose choice() prefers seeds of one kind (to force a screen check-in)."""

    def __init__(self, kind: str | None = None) -> None:
        super().__init__(7)
        self.kind = kind

    def choice(self, seq):  # type: ignore[override]
        if self.kind:
            for item in seq:
                if getattr(item, "kind", None) == self.kind:
                    return item
        return super().choice(seq)


def _cfg(tmp_path: Path, **idle: object) -> AppConfig:
    base = dict(
        sleepy_after_s=300.0, asleep_after_s=600.0, proactive_min_s=10.0, proactive_max_s=10.0,
        proactive_max_per_hour=2, screen_checkin=False, scheduler_interval_s=30.0, quiet_after_s=45.0,
    )
    base.update(idle)
    return AppConfig(
        idle=IdleSection(**base),  # type: ignore[arg-type]
        paths=PathsSection(memory_dir=str(tmp_path / "memory"), requests_log=str(tmp_path / "requests.jsonl")),
    )


async def _server(tmp_path: Path, *, quota=None, rng=None, brain=None, clock=None, **idle: object):
    cfg = _cfg(tmp_path, **idle)
    clock = clock or Clock()
    ctl = IdleController(cfg, state_path=tmp_path / "memory" / "idle_state.json", rng=rng or PickRng(), start=clock.t)
    server = OrbServer(
        cfg, brain or FakeBrain(), FakeTTS(), idle=ctl, quota=quota or StubQuota(), clock=clock,
        config_path=tmp_path / "config.toml", screenshot_timeout_s=2.0,
    )
    port = await server.start(port=0, background=False)
    return server, f"http://127.0.0.1:{port}", clock, ctl


async def _recv_type(ws, kind: str, timeout: float = 5.0) -> dict:
    while True:
        msg = await ws.receive_json(timeout=timeout)
        if msg.get("type") == kind:
            return msg


# --------------------------------------------------------------- scheduler


async def test_scheduler_fires_proactive_with_distinct_event_shape(tmp_path: Path) -> None:
    brain = FakeBrain()
    server, base, clock, ctl = await _server(tmp_path, brain=brain)
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}) as ws:
            clock.t += 5
            assert await server.scheduler_tick() is None  # cooldown (10 s) not over yet
            clock.t += 10
            event = await server.scheduler_tick()
            assert event is not None
            assert set(event) == {
                "type", "id", "reply", "emotion", "sfx", "mood", "source", "input_source", "display", "speak"
            }
            assert event["type"] == "proactive" and event["source"] == "proactive"
            assert (event["input_source"], event["display"], event["speak"]) == ("proactive", "both", True)
            assert (await _recv_type(ws, "idle"))["state"] == "awake"
            assert await _recv_type(ws, "proactive") == event
        assert brain.calls[0][0] == "proactive" and brain.calls[0][2] is None
        # /tts serves the proactive reply like any other
        assert event["id"] in server._replies  # noqa: SLF001
    finally:
        await server.stop()


async def test_scheduler_needs_a_connected_client(tmp_path: Path) -> None:
    server, _base, clock, _ = await _server(tmp_path)
    try:
        clock.t += 100
        assert await server.scheduler_tick() is None
    finally:
        await server.stop()


async def test_quota_guard_blocks_proactive(tmp_path: Path) -> None:
    quota = StubQuota(ok=False)
    server, base, clock, _ = await _server(tmp_path, quota=quota)
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}):
            clock.t += 100
            assert await server.scheduler_tick() is None
            assert quota.calls == 1
    finally:
        await server.stop()


async def test_real_quota_guard_keeps_reserve_for_user(tmp_path: Path) -> None:
    """remaining (500 - 401 = 99) is not above reserve_for_user (100): no proactive turn."""
    cfg = _cfg(tmp_path)
    log = Path(cfg.paths.requests_log)
    now = datetime.now(timezone.utc)
    for _ in range(401):
        log_request(provider="g", model="m", est_input_tokens=1, latency_ms=1, ok=True, path=log, ts=now)
    guard = QuotaGuard(cfg)
    assert guard.remaining() == 99 and not guard.can_proactive()
    server, base, clock, _ = await _server(tmp_path, quota=guard)
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}):
            clock.t += 100
            assert await server.scheduler_tick() is None
        log_request(provider="g", model="m", est_input_tokens=1, latency_ms=1, ok=False, path=log, ts=now)
        assert not guard.can_proactive()  # failed requests do not change the count
    finally:
        await server.stop()


async def test_per_hour_cap(tmp_path: Path) -> None:
    server, base, clock, _ = await _server(tmp_path, proactive_max_per_hour=1)
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}) as ws:
            clock.t += 20
            assert await server.scheduler_tick() is not None
            clock.t += 20  # cooldown over, but 1 per hour
            assert await server.scheduler_tick() is None
            clock.t += 3600
            # the user is around (otherwise an hour of silence means the orb is asleep)
            await ws.send_json({"type": "activity", "last_interaction_ms": 0, "cursor_speed": 0})
            await ws.send_json({"type": "settings_get"})  # barrier: same socket, handled in order
            await _recv_type(ws, "settings")
            assert await server.scheduler_tick() is not None
    finally:
        await server.stop()


async def test_hovered_and_recent_chat_block_proactive(tmp_path: Path) -> None:
    server, base, clock, _ = await _server(tmp_path)
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}) as ws:
            clock.t += 20
            await ws.send_json({"type": "activity", "last_interaction_ms": 0, "cursor_speed": 0, "orb_hovered": True})
            await _recv_type(ws, "idle")
            assert await server.scheduler_tick() is None  # hovering the orb

            await ws.send_json({"type": "activity", "last_interaction_ms": 0, "cursor_speed": 0, "orb_hovered": False})
            await ws.send_json({"type": "settings_get"})  # barrier
            await _recv_type(ws, "settings")
            assert not server._hovered  # noqa: SLF001
            await ws.send_json({"type": "chat", "text": "hello"})
            await _recv_type(ws, "reply")
            clock.t += 30
            assert await server.scheduler_tick() is None  # within quiet_after_s (45) of the chat
            clock.t += 20
            assert await server.scheduler_tick() is not None
    finally:
        await server.stop()


async def test_activity_drives_idle_state_and_asleep_blocks(tmp_path: Path) -> None:
    server, base, clock, ctl = await _server(tmp_path)
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}) as ws:
            clock.t += 20
            await ws.send_json({"type": "activity", "last_interaction_ms": 0, "cursor_speed": 0, "orb_hovered": False})
            assert (await _recv_type(ws, "idle"))["state"] == "awake"
            clock.t += 320  # the user walked away
            await ws.send_json({"type": "activity", "last_interaction_ms": 320_000, "cursor_speed": 0})
            assert (await _recv_type(ws, "idle"))["state"] == "sleepy"
            clock.t += 300
            await ws.send_json({"type": "activity", "last_interaction_ms": 620_000, "cursor_speed": 0})
            assert (await _recv_type(ws, "idle"))["state"] == "asleep"
            assert await server.scheduler_tick() is None  # asleep: no proactive
            await ws.send_json({"type": "activity", "last_interaction_ms": 0, "cursor_speed": 120})
            assert (await _recv_type(ws, "idle"))["state"] == "awake"
            assert await server.scheduler_tick() is not None
    finally:
        await server.stop()


async def test_bad_activity_values_are_ignored(tmp_path: Path) -> None:
    server, base, clock, _ = await _server(tmp_path)
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}) as ws:
            await ws.send_json({"type": "activity", "last_interaction_ms": "nope", "cursor_speed": None})
            assert (await _recv_type(ws, "idle"))["state"] == "awake"
    finally:
        await server.stop()


async def test_idle_state_persisted(tmp_path: Path) -> None:
    server, base, clock, ctl = await _server(tmp_path)
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}):
            clock.t += 20
            assert await server.scheduler_tick() is not None
    finally:
        await server.stop()
    state = json.loads((tmp_path / "memory" / "idle_state.json").read_text())
    assert state["last_proactive_at"] == clock.t
    assert len(state["recent_seed_ids"]) == 1 and state["recent_seed_ids"][0] in {s.id for s in SEEDS}

    # A restart right after must respect the minimum cooldown from last_proactive_at.
    again = IdleController(_cfg(tmp_path), state_path=tmp_path / "memory" / "idle_state.json", start=clock.t)
    assert again.last_proactive_at == clock.t
    assert again.next_proactive_at >= clock.t + 10


async def test_brain_failure_keeps_scheduler_alive(tmp_path: Path) -> None:
    class Broken(FakeBrain):
        async def proactive_turn(self, seed_text, chat_id=None, image=None):
            raise RuntimeError("model down")

    server, base, clock, _ = await _server(tmp_path, brain=Broken())
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}):
            clock.t += 20
            assert await server.scheduler_tick() is None
            assert not server._busy.locked()  # noqa: SLF001
    finally:
        await server.stop()


async def test_proactive_test_endpoint_uses_proactive_type(tmp_path: Path) -> None:
    server, base, _clock, _ = await _server(tmp_path)
    try:
        async with aiohttp.ClientSession() as s:
            async with s.post(f"{base}/proactive/test", params={"token": server.token}) as r:
                body = await r.json()
        assert body["type"] == "proactive" and body["source"] == "proactive"
    finally:
        await server.stop()


# --------------------------------------------------------- screen check-in


async def test_screen_checkin_off_never_requests_screenshot(tmp_path: Path) -> None:
    brain = FakeBrain()
    server, base, clock, ctl = await _server(tmp_path, brain=brain, rng=PickRng("screen_checkin"))
    try:
        assert all(s.kind != "screen_checkin" for s in ctl.available_seeds())
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}) as ws:
            assert await server.request_screenshot() is None
            clock.t += 20
            event = await server.scheduler_tick()
            assert event is not None and ctl.last_seed.kind != "screen_checkin"
            seen = [await ws.receive_json(timeout=5) for _ in range(2)]
            assert [m["type"] for m in seen] == ["idle", "proactive"]
        assert brain.calls[0][2] is None
    finally:
        await server.stop()


async def test_screen_checkin_on_requests_screenshot_from_renderer(tmp_path: Path) -> None:
    brain = FakeBrain()
    server, base, clock, ctl = await _server(
        tmp_path, brain=brain, rng=PickRng("screen_checkin"), screen_checkin=True
    )
    png = b"\x89PNG-mocked-capture"
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}) as ws:
            clock.t += 20
            tick = asyncio.create_task(server.scheduler_tick())
            req = await _recv_type(ws, "request_screenshot")
            await ws.send_json({
                "type": "screenshot", "id": req["id"], "ok": True,
                "image_b64": base64.b64encode(png).decode(), "image_mime": "image/png",
            })
            event = await asyncio.wait_for(tick, 5)
            assert event is not None and event["type"] == "proactive"
            assert ctl.last_seed.kind == "screen_checkin"
        assert brain.calls[0][0] == "proactive"
        assert brain.calls[0][2] == (png, "image/png")
    finally:
        await server.stop()


async def test_screen_checkin_capture_failure_falls_back_to_text(tmp_path: Path) -> None:
    brain = FakeBrain()
    server, base, clock, _ = await _server(tmp_path, brain=brain, rng=PickRng("screen_checkin"), screen_checkin=True)
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}) as ws:
            clock.t += 20
            tick = asyncio.create_task(server.scheduler_tick())
            req = await _recv_type(ws, "request_screenshot")
            await ws.send_json({"type": "screenshot", "id": req["id"], "ok": False})
            assert (await asyncio.wait_for(tick, 5)) is not None
        assert brain.calls[0][2] is None
    finally:
        await server.stop()


async def test_screen_checkin_timeout_falls_back_to_text(tmp_path: Path) -> None:
    brain = FakeBrain()
    server, base, clock, _ = await _server(tmp_path, brain=brain, rng=PickRng("screen_checkin"), screen_checkin=True)
    server.screenshot_timeout_s = 0.05
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}):
            clock.t += 20
            assert (await server.scheduler_tick()) is not None  # renderer never answered
        assert brain.calls[0][2] is None and not server._pending_shots  # noqa: SLF001
    finally:
        await server.stop()


# ----------------------------------------------------------------- watchdog


async def test_server_watchdog_only_after_first_client(tmp_path: Path) -> None:
    cfg = AppConfig(companion=CompanionSection(orphan_timeout_s=30.0))
    clock = Clock()
    server = OrbServer(cfg, FakeBrain(), FakeTTS(), clock=clock)
    port = await server.start(port=0, background=False)
    base = f"http://127.0.0.1:{port}"
    try:
        clock.t += 1000
        assert not server.watchdog_check()  # never connected: Electron may still be starting
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(f"{base}/ws", params={"token": server.token}):
                clock.t += 1000
                assert not server.watchdog_check()  # connected
            for _ in range(100):  # the server notices the close asynchronously
                if not server._sockets:  # noqa: SLF001
                    break
                await asyncio.sleep(0.01)
            clock.t += 29
            assert not server.watchdog_check() and not server.orphaned.is_set()
            async with s.ws_connect(f"{base}/ws", params={"token": server.token}):  # reconnect resets
                clock.t += 60
                assert not server.watchdog_check()
            for _ in range(100):
                if not server._sockets:  # noqa: SLF001
                    break
                await asyncio.sleep(0.01)
            clock.t += 30
            assert server.watchdog_check() and server.orphaned.is_set()
    finally:
        await server.stop()


async def test_server_watchdog_loop_sets_orphaned(tmp_path: Path) -> None:
    cfg = AppConfig(companion=CompanionSection(orphan_timeout_s=0.2))
    server = OrbServer(cfg, FakeBrain(), FakeTTS())
    port = await server.start(port=0)  # background loops on, real clock
    try:
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(f"http://127.0.0.1:{port}/ws", params={"token": server.token}):
                pass
        await asyncio.wait_for(server.orphaned.wait(), 5)
    finally:
        await server.stop()


def test_watch_parent_pipe_calls_back_on_eof() -> None:
    called: list[bool] = []
    checks = iter([False, False, True])
    thread = watch_parent_pipe(io.BytesIO(), lambda: called.append(True), closed=lambda _s: next(checks), poll_s=0.01)
    thread.join(5)
    assert called == [True] and thread.daemon


async def test_server_exits_when_parent_pipe_closes() -> None:
    root = Path(__file__).resolve().parents[1]
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "core.orb_server", "--fake", "--port", "0", "--parent-pipe",
        cwd=str(root), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        line = (await asyncio.wait_for(proc.stdout.readline(), 20)).decode()
        assert line.startswith("ORB_READY ")
        proc.stdin.close()  # what the OS does when the terminal dies
        assert await asyncio.wait_for(proc.wait(), 10) == 0
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


# ----------------------------------------------------------------- settings


async def test_settings_get_set_persist_only_orb_section(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text('[ui]\ntheme = "mono"\n\n[custom]\nkeep = 1\n', encoding="utf-8")
    server, base, _clock, _ = await _server(tmp_path)
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}) as ws:
            await ws.send_json({"type": "settings_get"})
            assert await _recv_type(ws, "settings") == {"type": "settings", "theme": "midnight", "muted": False}
            await ws.send_json({"type": "settings_set", "theme": "amber", "muted": True})
            assert await _recv_type(ws, "settings") == {"type": "settings", "theme": "amber", "muted": True}
            await ws.send_json({"type": "settings_set", "theme": "neon"})
            assert (await _recv_type(ws, "error"))["error"] == "invalid_theme"
    finally:
        await server.stop()
    raw = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    assert raw["orb"] == {"theme": "amber", "muted": True}
    assert raw["ui"] == {"theme": "mono"} and raw["custom"] == {"keep": 1}  # untouched
    assert load_config(cfg_path).orb == OrbSection(theme="amber", muted=True)


def test_config_roundtrip_phase4_fields(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    cfg = AppConfig()
    assert cfg.idle.scheduler_interval_s == 30 and cfg.idle.quiet_after_s == 45
    assert cfg.companion.orphan_timeout_s == 30 and cfg.orb == OrbSection()
    cfg.idle.quiet_after_s = 12
    cfg.companion.orphan_timeout_s = 5
    cfg.orb.theme = "mono"
    save_config(cfg, path)
    back = load_config(path)
    assert back.idle.quiet_after_s == 12 and back.companion.orphan_timeout_s == 5 and back.orb.theme == "mono"
    save_section("orb", {"muted": True}, path)
    again = load_config(path)
    assert again.orb.muted and again.orb.theme == "mono" and again.idle.quiet_after_s == 12


def test_repo_config_has_phase4_defaults() -> None:
    cfg = load_config(Path(__file__).resolve().parents[1] / "config.toml")
    assert cfg.idle.screen_checkin is False  # opt-in, off by default
    assert cfg.orb.theme in {"midnight", "mono", "amber"}


@pytest.mark.parametrize("theme", ["midnight", "mono", "amber"])
def test_orb_themes_match_terminal_theme_names(theme: str) -> None:
    from core.orb_server import ORB_THEMES
    from ui.theme import THEME_NAMES

    assert theme in ORB_THEMES and theme in THEME_NAMES
