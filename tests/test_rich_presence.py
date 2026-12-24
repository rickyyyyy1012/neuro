"""The status on the user's own Discord profile. Offline: the Discord app is a pair of fake streams."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import struct
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("discord")

from core.config import AppConfig, load_config  # noqa: E402
from discord_bot.features.rich_presence import (  # noqa: E402
    CLOSE, FRAME, HANDSHAKE, PING, PONG, DiscordApp, PresenceError, RichPresence, build_activity, read_stats, setup,
)
from discord_bot.service_client import ServiceUnavailable  # noqa: E402

STATS = {"facts_total": 1234, "relations": 1, "requests_today": 64, "requests_limit": 1000, "turns_today": 50, "topics": 39}
PICTURE = "https://cdn.discordapp.com/avatars/1/a.png?size=512"


def _frame(opcode: int, body: Any) -> bytes:
    raw = json.dumps(body).encode()
    return struct.pack("<II", opcode, len(raw)) + raw


class FakeDiscord:
    """Reads what is written to it and answers at once."""

    def __init__(self, *, before: list[bytes] | None = None, evt: str | None = None, refuse: bool = False) -> None:
        self.before, self.evt, self.refuse = before or [], evt, refuse
        self.got: list[tuple[int, Any]] = []
        self.connects = 0
        self.closed = False

    async def connect(self) -> tuple[Any, Any]:
        self.connects += 1
        self.closed = False
        self.reader = asyncio.StreamReader()
        return self.reader, self

    def write(self, data: bytes) -> None:
        opcode, length = struct.unpack("<II", data[:8])
        assert length == len(data) - 8
        body = json.loads(data[8:])
        self.got.append((opcode, body))
        if self.reader.at_eof():  # the app is gone
            return
        if opcode == HANDSHAKE:
            self.reader.feed_data(_frame(CLOSE, {"code": 4000}) if self.refuse else _frame(FRAME, {"evt": "READY", "nonce": None}))
        elif opcode == FRAME:
            for raw in self.before:
                self.reader.feed_data(raw)
            self.reader.feed_data(_frame(FRAME, {"nonce": body["nonce"], "evt": self.evt, "data": {"code": 4000}}))

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class FakeService:
    def __init__(self, **answers: Any) -> None:
        self.answers = answers

    async def get_json(self, path: str) -> Any:
        answer = self.answers.get(path.strip("/").replace("/", "_"))
        if isinstance(answer, Exception):
            raise answer
        return answer


def _bot(service: Any) -> Any:
    avatar = SimpleNamespace(url=PICTURE)
    avatar.with_static_format = avatar.with_size = lambda _value: avatar
    loops: list[Any] = []
    return SimpleNamespace(
        application_id=42, user=SimpleNamespace(display_avatar=avatar), service=service, loops=loops, add_loop=loops.append,
    )


def test_what_it_says() -> None:
    activity = build_activity(STATS, PICTURE, 1000)
    assert activity["details"] == "Training Neuro" and activity["status_display_type"] == 2
    assert activity["state"] == "1,234 memories · 1 link · 6% load"
    assert activity["assets"] == {"large_image": PICTURE, "large_text": "50 messages today · 39 topics"}
    assert activity["timestamps"] == {"start": 1000}


def test_without_numbers_or_a_picture() -> None:
    activity = build_activity({}, None, 1000)
    assert activity["details"] == "Training Neuro" and "state" not in activity and "assets" not in activity
    assert build_activity({"requests_today": 5, "requests_limit": 0}, PICTURE, 1)["assets"]["large_text"] == "Neuro"


async def test_the_numbers_come_from_the_brain_page_or_the_status() -> None:
    assert await read_stats(FakeService(brain_data={"stats": STATS})) == STATS
    status = {"memory": {"facts_total": 3}, "requests_today": 1, "requests_limit": 10, "mood": {}}
    assert await read_stats(FakeService(status=status)) == {"facts_total": 3, "requests_today": 1, "requests_limit": 10}
    assert (await read_stats(FakeService(status={**status, "memory": None})))["requests_limit"] == 10
    assert await read_stats(FakeService(brain_data=ServiceUnavailable())) == {}


async def test_one_handshake_then_updates_and_a_ping_is_answered() -> None:
    discord = FakeDiscord(before=[_frame(PING, {"n": 1}), _frame(FRAME, {"nonce": "another"})])
    app = DiscordApp(discord.connect)
    await app.show(42, {"details": "a"})
    await app.show(42, {"details": "b"})
    assert discord.got[0] == (HANDSHAKE, {"v": 1, "client_id": "42"}) and discord.connects == 1
    assert [body["args"]["activity"]["details"] for opcode, body in discord.got if opcode == FRAME] == ["a", "b"]
    assert (PONG, {"n": 1}) in discord.got


@pytest.mark.parametrize("fault", [{"evt": "ERROR"}, {"refuse": True}, {"before": [struct.pack("<II", FRAME, 2**31)]}])
async def test_after_a_failure_it_connects_again(fault: dict[str, Any]) -> None:
    discord = FakeDiscord(**fault)
    app = DiscordApp(discord.connect)
    for _ in range(2):
        with pytest.raises(PresenceError):
            await app.show(42, {})
        assert discord.closed
    assert discord.connects == 2


async def test_discord_was_closed_and_opened_again() -> None:
    discord = FakeDiscord()
    app = DiscordApp(discord.connect)
    await app.show(42, {})
    discord.reader.feed_eof()
    with pytest.raises(PresenceError):
        await app.show(42, {})
    await app.show(42, {})
    assert discord.connects == 2


async def test_the_loop_survives_without_discord_and_logs_it_once(caplog: pytest.LogCaptureFixture) -> None:
    async def nobody() -> Any:
        raise PresenceError("Discord is not running")

    caplog.set_level("INFO")
    presence = RichPresence(_bot(FakeService()), DiscordApp(nobody))
    await presence.update()
    await presence.update()
    assert len(caplog.records) == 1


async def test_the_status_goes_away_when_the_loop_ends() -> None:
    discord = FakeDiscord()

    async def stop(_seconds: float) -> None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await RichPresence(_bot(FakeService(brain_data={"stats": STATS})), DiscordApp(discord.connect), stop).run()
    activity = discord.got[-1][1]["args"]["activity"]
    assert discord.closed and activity["assets"]["large_image"] == PICTURE and "1 link" in activity["state"]


def test_the_setting(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[rich_presence]\nenabled = false\n", encoding="utf-8")
    off, on = _bot(None), _bot(None)
    setup(off, lambda: load_config(path))
    setup(on, AppConfig)
    assert off.loops == [] and len(on.loops) == 1
