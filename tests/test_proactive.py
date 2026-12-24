"""The service's proactive scheduler (chat is its activity signal) and last-client watchdog.

All offline: FakeBrain/FakeTTS, a fake clock, stub quota guards. No wall-clock waiting.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import random
import tomllib
from typing import Any

import aiohttp
import pytest

from core.config import (
    AppConfig,
    CompanionSection,
    IdleSection,
    PathsSection,
    load_config,
    save_config,
)
from core.idle import SEEDS, IdleController, IdleState
from core.fakes import FakeBrain, FakeTTS
from core.companion_service import CompanionService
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
    server = CompanionService(
        cfg, brain or FakeBrain(), FakeTTS(), idle=ctl, quota=quota or StubQuota(), clock=clock,
    )
    port = await server.start(port=0, background=False)
    return server, f"http://127.0.0.1:{port}", clock, ctl


async def _say(ws: Any, **extra: Any) -> None:
    """One chat turn, up to its reply."""
    await ws.send_json({"type": "chat", "text": "hello", **extra})
    while (await ws.receive_json(timeout=5))["type"] != "reply":
        pass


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
                "type", "id", "reply", "mood", "source", "input_source", "display", "speak",
            }
            assert event["type"] == "proactive" and event["source"] == "proactive"
            assert (event["input_source"], event["display"], event["speak"]) == ("proactive", "all", False)  # not in a call
            assert await ws.receive_json(timeout=5) == event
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
    cfg.model.default = "m"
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
        log_request(provider="g", model="m", est_input_tokens=1, latency_ms=1, ok=False, error="rate_limited_429",
                    path=log, ts=now)
        assert guard.remaining() == 99  # a refused request does not change the count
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
            await _say(ws)  # the user is around, otherwise an hour of silence means asleep
            clock.t += 50
            assert await server.scheduler_tick() is not None
    finally:
        await server.stop()


async def test_recent_chat_blocks_proactive(tmp_path: Path) -> None:
    server, base, clock, _ = await _server(tmp_path)
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}) as ws:
            clock.t += 20
            await _say(ws)
            clock.t += 30
            assert await server.scheduler_tick() is None  # within quiet_after_s (45) of the chat
            clock.t += 20
            assert await server.scheduler_tick() is not None
    finally:
        await server.stop()


@pytest.mark.parametrize(("client", "source"), [
    ("terminal", None), ("discord", "discord"), ("discord", "discord-voice"), ("discord", "discord-reaction"),
])
async def test_silence_puts_it_to_sleep_and_a_message_from_any_client_wakes_it(
    tmp_path: Path, client: str, source: str | None
) -> None:
    server, base, clock, ctl = await _server(tmp_path, proactive_max_per_hour=100)
    seen = []
    try:
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"{base}/ws", params={"token": server.token, "client": client}) as ws:
            for silence in (299, 1, 299, 1):  # no message since the start
                clock.t += silence
                seen.append(((await server.scheduler_tick()) is not None, ctl.state))
            assert seen == [
                (True, IdleState.AWAKE), (False, IdleState.SLEEPY),  # 1 s later: only the cooldown stops it
                (False, IdleState.SLEEPY), (False, IdleState.ASLEEP),  # nobody answered the first; asleep_after_s (600)
            ]

            await _say(ws, source="watch")  # the bot's timer is not the user; a terminal cannot claim it
            clock.t += 50
            assert ((await server.scheduler_tick()) is None) is (client == "discord")
            await _say(ws, source=source)
            clock.t += 50
            assert await server.scheduler_tick() is not None and ctl.state is IdleState.AWAKE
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


async def test_screen_checkin_asks_in_text_only(tmp_path: Path) -> None:
    brain = FakeBrain()
    server, base, clock, ctl = await _server(tmp_path, brain=brain, rng=PickRng("screen_checkin"), screen_checkin=True)
    try:
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}/ws", params={"token": server.token}):
            clock.t += 20
            assert await server.scheduler_tick() is not None and ctl.last_seed.kind == "screen_checkin"
        assert brain.calls == [("proactive", ctl.last_seed.text, None)]
    finally:
        await server.stop()


# ----------------------------------------------------------------- watchdog


async def test_server_watchdog_only_after_first_client(tmp_path: Path) -> None:
    cfg = AppConfig(companion=CompanionSection(orphan_timeout_s=30.0))
    clock = Clock()
    server = CompanionService(cfg, FakeBrain(), FakeTTS(), clock=clock)
    port = await server.start(port=0, background=False)
    base = f"http://127.0.0.1:{port}"
    try:
        clock.t += 1000
        assert not server.watchdog_check()  # never connected: the first client may still be starting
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
    server = CompanionService(cfg, FakeBrain(), FakeTTS(), shutdown_on_last_client=True)
    port = await server.start(port=0)  # background loops on, real clock
    try:
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(f"http://127.0.0.1:{port}/ws", params={"token": server.token}):
                pass
        await asyncio.wait_for(server.orphaned.wait(), 5)
    finally:
        await server.stop()


# ------------------------------------------------------------------- config


def test_config_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    cfg = AppConfig()
    assert cfg.idle.scheduler_interval_s == 30 and cfg.idle.quiet_after_s == 45
    assert cfg.companion.orphan_timeout_s == 30
    cfg.idle.quiet_after_s = 12
    cfg.companion.orphan_timeout_s = 5
    save_config(cfg, path)
    back = load_config(path)
    assert back.idle.quiet_after_s == 12 and back.companion.orphan_timeout_s == 5


def test_a_saved_config_has_no_orb_or_stt_left(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    save_config(AppConfig(), path)
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    assert not {"orb", "stt", "sfx"} & set(raw) and not {"orb", "stt", "sfx"} & set(AppConfig().to_dict())
    assert "voice_mute_orb" not in raw.get("discord", {}) and "port" not in raw["companion"]
    assert load_config(path).idle.screen_checkin is False  # opt-in, off by default
