"""Phase 9: ``/watch``, offline. The clock, the screen, Discord and the service are fakes."""

from __future__ import annotations

import asyncio
from pathlib import Path
import time
import types
from typing import Any

import pytest

pytest.importorskip("discord")

from core.brain import CompanionBrain  # noqa: E402
from core.companion_service import CompanionService, routing  # noqa: E402
from core.config import AppConfig, WatchSection, load_config, save_config  # noqa: E402
from core.history import ChatHistory  # noqa: E402
from core.fakes import FakeBrain, FakeTTS  # noqa: E402
from discord_bot import bridge_screen as screen_part  # noqa: E402
from discord_bot.bridge import Bridge  # noqa: E402
from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.config import DiscordConfig, load_discord_config  # noqa: E402
from discord_bot.screen import ScreenCaptureError  # noqa: E402
from discord_bot.watch import ScreenWatch  # noqa: E402
from tests.test_discord_bot import (  # noqa: E402
    CHANNEL_ID, FRIENDS_ID, OWNER_ID, TWO_CHANNELS, FakeChannel, FakeInteraction, FakeService,
)

REPO = Path(__file__).resolve().parents[1]
OWNER = types.SimpleNamespace(id=OWNER_ID, display_name="Ric")
GUEST = types.SimpleNamespace(id=8, display_name="Alice")
START = 1_000_000.0


class FakeTime:
    """A clock that only moves when the test says so."""

    def __init__(self) -> None:
        self.now = START
        self.watch: ScreenWatch | None = None
        self._sleeping = False
        self._wake = asyncio.Event()

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        until, self._sleeping = self.now + seconds, True
        while self.now < until:
            await self._wake.wait()
        self._sleeping = False

    async def _settle(self) -> None:
        """Until the watch sleeps again, so a capture that was due is done (it goes through a thread)."""
        async with asyncio.timeout(5):
            await asyncio.sleep(0)
            while self.watch is not None and self.watch.running and not self._sleeping:
                await asyncio.sleep(0.002)

    async def advance(self, seconds: float) -> None:
        await self._settle()
        self.now += seconds
        wake, self._wake = self._wake, asyncio.Event()
        wake.set()
        await asyncio.sleep(0)
        await self._settle()


@pytest.fixture
def shots(monkeypatch: pytest.MonkeyPatch) -> list[bytes]:
    taken: list[bytes] = []

    def capture() -> bytes:
        taken.append(b"png%d" % len(taken))
        return taken[-1]

    monkeypatch.setattr(screen_part, "capture_primary_png", capture)
    return taken


@pytest.fixture
async def watching() -> Any:
    """Builds a bridge with a fake clock; its watch is stopped afterwards."""
    bridges: list[Bridge] = []

    def build(**watch: Any) -> tuple[Bridge, FakeChannel, FakeService, FakeTime, list[str], Any]:
        service, clock, answers = FakeService(), FakeTime(), []
        config = DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID, channels=dict(TWO_CHANNELS),
                               owner_user_id=OWNER_ID, watch=WatchSection(**watch))
        bridge = Bridge(config, service)
        bridge.channel = FakeChannel()
        bridge.watch = ScreenWatch(config.watch, sleep=clock.sleep, clock=clock.clock)
        clock.watch = bridge.watch
        bridges.append(bridge)

        async def respond(text: str) -> None:
            answers.append(text)

        return bridge, bridge.channel, service, clock, answers, respond

    yield build
    for bridge in bridges:
        await bridge.watch.stop()


async def test_the_first_capture_comes_after_one_interval(shots: list[bytes], watching: Any) -> None:
    bridge, _main, service, clock, answers, respond = watching()
    friends = FakeChannel(FRIENDS_ID)
    await bridge.watch_on(OWNER, friends, respond)
    assert answers == ["Watching every 600s, max 6/hour."] and bridge.watch.watch_channel_id == FRIENDS_ID
    await clock.advance(599)
    assert shots == [] and service.sent == []
    await clock.advance(1)
    sent, = service.sent
    assert sent.pop("request_id") and sent == {
        "text": "Look at my screen.", "chat_id": "Friends", "image": (shots[0], "image/png"), "reply_to": None,
        "speaker": {"id": "7", "name": "Ric", "is_owner": True}, "source": "watch",
        "channel_id": FRIENDS_ID,
    }
    await clock.advance(600)
    assert len(service.sent) == 2


async def test_the_hourly_cap(shots: list[bytes], watching: Any) -> None:
    bridge, channel, service, clock, _answers, respond = watching(interval_s=600, max_per_hour=2)
    await bridge.watch_on(OWNER, channel, respond)
    for _ in range(5):
        await clock.advance(600)
    assert len(shots) == len(service.sent) == 2
    await bridge.watch_on(OWNER, channel, respond)  # turning it on again does not get around the cap
    await clock.advance(600)
    assert len(shots) == 2
    await clock.advance(600)  # an hour after the first capture
    assert len(shots) == 3 and bridge.watch.watch_count_hour == 1


async def test_status_and_off(shots: list[bytes], watching: Any) -> None:
    bridge, channel, _service, clock, answers, respond = watching()
    assert await bridge.watch_status_text() == "not watching"
    await bridge.watch_on(OWNER, channel, respond)
    since = time.strftime("%H:%M", time.localtime(START))
    assert await bridge.watch_status_text() == f"watching since {since}, 0 captures this hour"
    await clock.advance(600)
    assert await bridge.watch_status_text() == f"watching since {since}, 1 capture this hour"

    task = bridge.watch.watch_task
    await bridge.watch_off(OWNER, respond)
    assert answers[-1] == "Stopped watching." and task is not None and task.cancelled()
    await clock.advance(6000)
    assert len(shots) == 1 and await bridge.watch_status_text() == "not watching"
    await bridge.watch_off(OWNER, respond)
    assert answers[-1] == "not watching"


async def test_only_the_owner_can_turn_it_on_or_off(shots: list[bytes], watching: Any) -> None:
    bridge, channel, _service, clock, answers, respond = watching()
    await bridge.watch_on(GUEST, channel, respond)
    assert answers == [screen_part.SCREENSHOT_OWNER_ONLY] and not bridge.watch.running
    await bridge.watch_on(OWNER, channel, respond)
    await bridge.watch_off(GUEST, respond)
    assert answers[-1] == screen_part.SCREENSHOT_OWNER_ONLY and bridge.watch.running
    bridge.config.owner_user_id = 0  # not set: nobody
    await bridge.watch_on(OWNER, channel, respond)
    assert answers[-1] == screen_part.SCREENSHOT_NO_OWNER


async def test_a_failed_capture_is_not_counted_and_the_watch_goes_on(
    monkeypatch: pytest.MonkeyPatch, watching: Any
) -> None:
    results: list[Any] = [ScreenCaptureError("locked"), ValueError("a bug"), b"png", b"png"]

    def capture() -> bytes:
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(screen_part, "capture_primary_png", capture)
    bridge, channel, service, clock, _answers, respond = watching()
    await bridge.watch_on(OWNER, channel, respond)
    await clock.advance(600)
    await clock.advance(600)
    service.up = False
    await clock.advance(600)
    assert service.sent == [] and bridge.watch.watch_count_hour == 0
    service.up = True
    await clock.advance(600)
    assert len(service.sent) == 1 and bridge.watch.watch_count_hour == 1 and channel.sent == []


async def test_replies_are_posted_but_errors_only_logged(
    shots: list[bytes], watching: Any, caplog: pytest.LogCaptureFixture
) -> None:
    bridge, main, service, clock, _answers, respond = watching()
    friends = FakeChannel(FRIENDS_ID)
    await bridge.watch_on(OWNER, friends, respond)
    await clock.advance(600)
    await bridge.on_event({"type": "reply", "id": "r", "reply": "nice tabs", "input_source": "watch", "display": "all",
                           "request_id": service.sent[0]["request_id"]})
    assert friends.sent == ["nice tabs"]
    await clock.advance(600)
    await bridge.on_event({"type": "error", "error": "busy", "request_id": service.sent[1]["request_id"]})
    assert friends.sent == ["nice tabs"] and main.sent == [] and "no answer (busy)" in caplog.text


async def test_the_slash_command_and_closing_the_bot(shots: list[bytes]) -> None:
    config = DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID, owner_user_id=OWNER_ID)
    bot = NeuroBot(config, FakeService())  # type: ignore[arg-type]
    group = next(c for c in bot.tree.get_commands() if c.name == "watch")
    commands = {c.name: c for c in group.commands}  # type: ignore[union-attr]
    assert set(commands) == {"on", "off", "status"}

    async def call(name: str) -> str:
        interaction = FakeInteraction()
        await commands[name].callback(interaction)
        return interaction.log[-1][1]

    assert await call("status") == "not watching"
    assert await call("on") == "Watching every 600s, max 6/hour."
    assert (await call("status")).startswith("watching since ")
    assert await call("off") == "Stopped watching."
    await call("on")
    bot.service.close = lambda: asyncio.sleep(0)  # type: ignore[method-assign, assignment]
    await bot.close()
    assert not bot.bridge.watch.running


# ----------------------------------------------------------------- service


def test_a_watch_turn_is_routed_like_a_screenshot() -> None:
    assert routing("watch") == {**routing("screenshot"), "input_source": "watch"}
    source = CompanionService._input_source  # noqa: SLF001
    assert source("discord", {"source": "watch"}) == "watch"
    assert source("terminal", {"source": "watch"}) == "terminal"  # only the bot sends it
    server = CompanionService(AppConfig(), FakeBrain(), FakeTTS())
    assert server._speaker("watch", {"speaker": {"id": "8", "is_owner": False}})["is_owner"] is True  # noqa: SLF001


async def test_a_watch_turn_goes_to_the_channels_chat(tmp_path: Path) -> None:
    class Model:
        async def generate_json(self, *_args: Any, **_kw: Any) -> dict[str, Any]:
            return {"reply": "nice tabs"}

    brain = CompanionBrain(AppConfig(), Model(), ChatHistory(tmp_path / "history"), mood_path=tmp_path / "mood.json",
                           schema={})
    await brain.companion_turn("Look at my screen.", chat_id="Friends", image=(b"png", "image/png"),
                               input_source="watch")
    assert [chat.title for chat in brain.history.list_chats()] == ["Friends"]


# ------------------------------------------------------------------ config


def test_watch_config(tmp_path: Path) -> None:
    assert load_config(REPO / "config.toml").watch == WatchSection(interval_s=600, max_per_hour=6)
    path = tmp_path / "config.toml"
    assert load_config(path).watch == WatchSection()
    path.write_text("[watch]\ninterval_s = 60\nmax_per_hour = 3\n", encoding="utf-8")
    config = load_config(path)
    assert load_discord_config(path).watch == config.watch == WatchSection(interval_s=60, max_per_hour=3)
    config.watch.interval_s = 1  # a running terminal must not write its own copy back
    save_config(config, path)
    assert load_config(path).watch.interval_s == 60


def test_a_tiny_interval_is_raised() -> None:
    assert ScreenWatch(WatchSection(interval_s=0)).interval_s == 10
