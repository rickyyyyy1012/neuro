"""What is cut short because the bot closes is found by the bot that starts next. Offline: everything is a fake."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

discord = pytest.importorskip("discord")
pytest.importorskip("audioop")

from core.config import AppConfig  # noqa: E402
from discord_bot.features import voice_notes  # noqa: E402
from discord_bot.handled import HANDLED_NAME, Handled  # noqa: E402
from tests.test_discord_bot import CHANNEL_ID, FakeAttachment, FakeChannel, _message  # noqa: E402
from tests.test_discord_missed import _answers, _new_bot, _texts  # noqa: E402
from tests.test_discord_outages import _at, _until  # noqa: E402
from tests.test_voice_notes import FakeModel, model, no_decoding  # noqa: E402, F401


def _bot(channel: FakeChannel, path: Path) -> Any:
    bot = _new_bot(channel, Handled(path))
    voice_notes.setup(bot, AppConfig)
    return bot


def _note(channel: FakeChannel, minutes: float = 1) -> Any:
    return _message("", channel=channel, at=_at(minutes), attachments=(FakeAttachment("voice-message.ogg", "audio/ogg", b"hello there"),))


async def _close_slowly(bot: Any, goes_on: Any) -> None:
    """Close the bot, and let what it was doing go on while it still leaves its call."""
    async def leave() -> None:
        goes_on.set()
        await asyncio.sleep(0.05)

    bot.bridge.leave_voice, bot.bridge.voice.voice_client = leave, object()
    await bot.close()


@pytest.mark.parametrize("when", ["just now", "missed", "one of several missed"])
async def test_a_voice_note_that_is_cut_short_is_found_again(tmp_path: Path, model: FakeModel, when: str) -> None:  # noqa: F811
    path, channel = tmp_path / HANDLED_NAME, FakeChannel()
    bot = _bot(channel, path)
    model.gate.clear()
    if when == "just now":
        await bot.on_ready()
        note = _note(channel)
        task = asyncio.create_task(bot.on_message(note))
        channel.past = [note]
    else:
        channel.past = [_note(channel, 2)]
        if when != "missed":
            channel.past.append(_message("well?", channel=channel, at=_at(1)))
        task = asyncio.create_task(bot.on_ready())
    await _until(model.started.is_set)
    await _close_slowly(bot, model.gate)
    await asyncio.gather(task, return_exceptions=True)
    assert _texts(bot) == [] and channel.sent == []
    assert (Handled(path).get(CHANNEL_ID) or 0) < channel.past[0].id

    again = _bot(channel, path)
    await again.on_ready()
    assert _texts(again) == ["[voice note] hello there" + ("\nwell?" if when == "one of several missed" else "")]
    await _answers(again)
    await again.close()
    assert Handled(path).get(CHANNEL_ID) == channel.past[-1].id


@pytest.mark.parametrize("missed", [False, True])
async def test_a_slow_picture_that_is_cut_short_is_found_again(tmp_path: Path, missed: bool) -> None:
    path, channel = tmp_path / HANDLED_NAME, FakeChannel()
    begun, loaded = asyncio.Event(), asyncio.Event()

    class Slow(FakeAttachment):
        async def read(self) -> bytes:
            begun.set()
            await loaded.wait()
            return self.data

    bot = _bot(channel, path)
    picture = _message("look", channel=channel, at=_at(1), attachments=(Slow("a.png", "image/png", b"png"),))
    if missed:
        channel.past = [picture]
        task = asyncio.create_task(bot.on_ready())
    else:
        await bot.on_ready()
        channel.past = [picture]
        task = asyncio.create_task(bot.on_message(picture))
    await begun.wait()
    await _close_slowly(bot, loaded)
    await asyncio.gather(task, return_exceptions=True)
    assert (Handled(path).get(CHANNEL_ID) or 0) < picture.id
    again = _bot(channel, path)
    await again.on_ready()
    await again.close()
    sent, = again.service.sent
    assert (sent["text"], sent["image"]) == ("look", (b"png", "image/png"))


async def test_what_comes_while_the_bot_closes_is_not_marked(tmp_path: Path) -> None:
    """A feature may take a message without doing anything with it any more, whichever feature that is."""
    path, channel = tmp_path / HANDLED_NAME, FakeChannel()
    bot = _new_bot(channel, Handled(path))
    going_on = asyncio.Event()

    async def feature(_message: Any) -> bool:
        await going_on.wait()
        return True

    bot.add_listener(feature)
    await bot.on_ready()
    message = _message("hi", channel=channel, at=_at(1))
    task = asyncio.create_task(bot.on_message(message))
    await asyncio.sleep(0)
    await _close_slowly(bot, going_on)
    await task
    assert Handled(path).get(CHANNEL_ID) is None or Handled(path).get(CHANNEL_ID) < message.id
