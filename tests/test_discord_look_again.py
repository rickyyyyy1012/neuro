"""A channel that could not be looked through for missed messages is looked at again, without waiting for a reconnect. Offline."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

discord = pytest.importorskip("discord")

from discord_bot import client as client_module  # noqa: E402
from discord_bot.client import SEEN_MESSAGES, ServiceUnavailable  # noqa: E402
from discord_bot.handled import HANDLED_NAME, Handled  # noqa: E402
from tests.test_discord_bot import CHANNEL_ID, FRIENDS_ID, FakeChannel, _http_error, _message  # noqa: E402
from tests.test_discord_missed import _answers, _new_bot, _no_service, _texts  # noqa: E402
from tests.test_discord_outages import Service, _at, _until  # noqa: E402


class Flaky(Service):
    """Cannot answer the first ``failures`` questions about its chats, although the bot is connected to it."""

    def __init__(self, failures: int) -> None:
        super().__init__()
        self.failures, self.asked, self.connected = failures, 0, True

    async def get_json(self, path: str) -> Any:
        self.asked += 1
        if self.asked <= self.failures:
            raise ServiceUnavailable("TimeoutError")
        return await super().get_json(path)


@pytest.fixture(autouse=True)
def pauses(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The pauses before each new look. They take no time."""
    taken: list[float] = []
    real = client_module.look_again_delay

    def short(attempt: int) -> float:
        taken.append(real(attempt))
        return 0.0

    monkeypatch.setattr(client_module, "look_again_delay", short)
    return taken


def _bot(channel: FakeChannel, failures: int = 0, handled: Handled | None = None) -> Any:
    return _new_bot(channel, handled, Flaky(failures))


async def _done(bot: Any) -> None:
    await _until(lambda: not bot._catch_up_tasks)  # noqa: SLF001


async def test_a_check_that_fails_is_done_again_after_growing_pauses(tmp_path: Path, pauses: list[float]) -> None:
    channel = FakeChannel()
    channel.past = [_message("one", channel=channel, at=_at(3)), _message("two", channel=channel, at=_at(1))]
    bot = _bot(channel, 3, Handled(tmp_path / HANDLED_NAME))
    await bot.on_ready()
    assert _texts(bot) == [] and Handled(tmp_path / HANDLED_NAME).get(CHANNEL_ID) is None
    await _done(bot)
    assert _texts(bot) == ["one\ntwo"]
    assert len(pauses) == 3 and pauses == sorted(set(pauses)) and pauses[0] >= 1
    await _answers(bot)
    await bot.close()
    assert Handled(tmp_path / HANDLED_NAME).get(CHANNEL_ID) == channel.past[-1].id
    assert max(map(client_module.look_again_delay, range(100))) == client_module.look_again_delay(1000)


async def test_only_the_channel_that_failed_is_looked_at_again() -> None:
    main, friends, looks = FakeChannel(), FakeChannel(FRIENDS_ID), []
    main.past, friends.past = ([_message(text, channel=channel, at=_at(1))] for text, channel in (("hi", main), ("yo", friends)))
    bot = _bot(main)
    bot.bridge.config.channels = {str(CHANNEL_ID): "Companion", str(FRIENDS_ID): "Friends"}

    async def fetch_channel(channel_id: int) -> FakeChannel:
        return friends if channel_id == FRIENDS_ID else main

    def watched(channel: FakeChannel, fails: int) -> None:
        real = channel.history

        async def history(**kw: Any) -> Any:
            looks.append(channel.id)
            if looks.count(channel.id) <= fails:
                raise _http_error(503, discord.DiscordServerError)
            async for message in real(**kw):
                yield message

        channel.history = history  # type: ignore[method-assign]

    bot.fetch_channel = fetch_channel
    watched(main, 2)
    watched(friends, 0)
    await bot.on_ready()
    await _done(bot)
    await bot.close()
    assert _texts(bot) == ["yo", "hi"] and looks == [CHANNEL_ID, FRIENDS_ID, CHANNEL_ID, CHANNEL_ID]


@pytest.mark.parametrize("error", [discord.Forbidden, discord.NotFound])
async def test_a_channel_that_is_closed_to_the_bot_is_not_asked_for_ever(error: Any, pauses: list[float]) -> None:
    channel = FakeChannel()

    async def history(**_kw: Any) -> Any:
        raise _http_error(403, error)
        yield

    channel.history = history  # type: ignore[method-assign]
    bot = _bot(channel)
    await bot.on_ready()
    await _done(bot)
    await bot.close()
    assert pauses == []


async def test_what_waits_is_sent_by_the_next_look_too() -> None:
    """What the bot has kept itself needs the same check, and it can fail in the same way."""
    channel = FakeChannel()
    bot = _bot(channel, 1)
    connect, bot.service.connect, bot.service.up = bot.service.connect, _no_service, False
    await bot.on_ready()
    await bot.on_message(_message("hello?", channel=channel, at=_at(1)))
    bot.service.connect, bot.service.up = connect, True
    await bot._service_back()  # noqa: SLF001
    await _done(bot)
    await bot.close()
    assert _texts(bot) == ["hello?"]


async def test_it_ends_when_the_service_goes_and_never_runs_twice(pauses: list[float]) -> None:
    channel = FakeChannel()
    channel.past = [_message("hi", channel=channel, at=_at(1))]
    bot = _bot(channel, 1)
    bot.service.connected = False  # gone again right after the check
    await bot.on_ready()
    await _done(bot)
    assert _texts(bot) == [] and len(pauses) == 1
    bot.service.connected, bot.service.asked = True, 0
    await asyncio.gather(bot._service_back(), bot._service_back())  # noqa: SLF001
    await _until(lambda: bot.service.sent)
    assert len(pauses) == 2  # of the two looks that began, the older one does not try again
    await _done(bot)
    await bot.close()
    assert _texts(bot) == ["hi"]


async def test_it_ends_with_the_bot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_module, "look_again_delay", lambda _attempt: 3600.0)
    channel = FakeChannel()
    channel.past = [_message("hi", channel=channel, at=_at(1))]
    bot = _bot(channel, 1)
    await bot.on_ready()
    assert bot._catch_up_tasks  # noqa: SLF001
    await bot.close()
    assert not bot._catch_up_tasks and _texts(bot) == []  # noqa: SLF001


async def test_more_missed_messages_than_the_bot_remembers(tmp_path: Path) -> None:
    channel, handled = FakeChannel(), Handled(tmp_path / HANDLED_NAME)
    handled.mark(CHANNEL_ID, 1)
    texts = [str(number) for number in range(SEEN_MESSAGES + 50)]
    channel.past = [_message(text, channel=channel, at=_at(1)) for text in texts]
    bot = _bot(channel, 1, handled)
    await bot.on_ready()
    await _done(bot)
    await bot.close()
    assert _texts(bot) == ["\n".join(texts)]


async def test_a_message_that_breaks_the_look_is_neither_marked_nor_asked_twice(tmp_path: Path) -> None:
    path, channel = tmp_path / HANDLED_NAME, FakeChannel()
    message = _message("hi", channel=channel, at=_at(1))
    channel.past = [message]
    bot = _bot(channel, 0, Handled(path))
    real, tries = bot.bridge.on_missed, []

    async def on_missed(*args: Any, **kw: Any) -> None:
        tries.append(1)
        if len(tries) == 1:
            raise RuntimeError("before it was asked")
        await real(*args, **kw)
        if len(tries) == 2:
            raise RuntimeError("after it was asked")

    bot.bridge.on_missed = on_missed
    await bot.on_ready()
    assert (Handled(path).get(CHANNEL_ID) or 0) < message.id
    await _done(bot)
    await bot.close()
    assert _texts(bot) == ["hi"] and len(tries) == 3
