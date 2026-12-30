"""A chat that only took the title of a channel's chat from its first message is not that channel's chat. Offline: everything is a fake."""

from __future__ import annotations

import types
from typing import Any

import pytest

discord = pytest.importorskip("discord")

from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.config import DiscordConfig  # noqa: E402
from tests.test_discord_bot import BOT_ID, CHANNEL_ID, OWNER_ID, FakeChannel, FakeService, _bridge, _message  # noqa: E402
from tests.test_discord_outages import Service, _at  # noqa: E402

OWNER = types.SimpleNamespace(id=OWNER_ID, display_name="Ric")
CHANNELS = {"chat_id": "c1", "title": "Companion", "auto_title": False}  # the chat of the channel
TYPED = {"chat_id": "c2", "title": "Companion", "auto_title": True}  # newer: a chat whose first message was "Companion"


def _said(text: str, minutes: float = 2) -> dict[str, str]:
    return {"ts": _at(minutes).isoformat(), "role": "user", "content": text}


def _chats(*chats: tuple[dict[str, Any], list[dict[str, str]]]) -> dict[str, Any]:
    """What the service answers: the list, newest first, and the messages of each chat."""
    return {"/history/list": [chat for chat, _ in chats],
            **{f"/history/{chat['chat_id']}/messages": messages for chat, messages in chats}}


def _both(in_channels: str, in_typed: str) -> dict[str, Any]:
    return _chats((TYPED, [_said("Companion", 9), _said(in_typed)]), (CHANNELS, [_said(in_channels)]))


async def _asked_after_a_start(responses: dict[str, Any], text: str) -> list[str]:
    """What the service is asked when the bot starts and finds ``text`` in the channel, written while it was away."""
    channel = FakeChannel()
    channel.past = [_message(text, channel=channel, at=_at(3))]
    bot: Any = NeuroBot(DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID, owner_user_id=OWNER_ID), Service(responses), None)

    async def fetch_channel(_channel_id: int) -> FakeChannel:
        return channel

    bot.fetch_channel = fetch_channel
    bot.bridge.follow.start = lambda: None
    bot._connection.user = discord.Object(BOT_ID)  # noqa: SLF001
    await bot.on_ready()
    await bot.close()
    return [sent["text"] for sent in bot.service.sent]


async def _asked_when_the_service_is_back(responses: dict[str, Any], text: str) -> int:
    """How often the service is asked for ``text``, which was written while it was away."""
    bridge, channel, service = _bridge(owner_user_id=OWNER_ID)
    service.up = False
    await bridge.on_message(_message(text, channel=channel, at=_at(3)))
    service.up = True
    service.responses = responses
    await bridge.send_unread()
    bridge.stop_all_typing()
    return len(service.sent)


# ------------------------------------------------- the chat of a channel


async def test_the_channels_chat_is_read_and_not_a_newer_one_that_took_its_title() -> None:
    bridge, _channel, _ = _bridge(FakeService(_both("in the channel", "elsewhere")))
    assert [entry["content"] for entry in await bridge._entries("Companion")] == ["in the channel"]  # noqa: SLF001


@pytest.mark.parametrize(("in_channels", "in_typed", "asked"), [
    ("something else", "you there?", ["you there?"]),  # the other chat has the same words: no answer to this one
    ("you there?", "something else", []),
])
async def test_only_the_channels_chat_tells_what_was_missed_at_a_start(in_channels: str, in_typed: str, asked: list[str]) -> None:
    assert await _asked_after_a_start(_both(in_channels, in_typed), "you there?") == asked


@pytest.mark.parametrize(("in_channels", "in_typed", "asked"), [("no", "yes", 1), ("yes", "no", 0)])
async def test_only_the_channels_chat_tells_what_the_service_took_after_all(in_channels: str, in_typed: str, asked: int) -> None:
    assert await _asked_when_the_service_is_back(_both(in_channels, in_typed), "yes") == asked


async def test_a_chat_that_only_took_the_title_is_no_channels_chat() -> None:
    responses = _chats((TYPED, [_said("Companion", 9), _said("you there?")]))
    bridge, _channel, _ = _bridge(FakeService(responses))
    assert await bridge._entries("Companion") == []  # noqa: SLF001
    assert await _asked_after_a_start(responses, "you there?") == ["you there?"]
    assert await _asked_when_the_service_is_back(responses, "you there?") == 1


async def test_a_chat_is_read_by_its_id_whatever_its_title_is() -> None:
    """Worked before as well: a channel can be mapped to an id, and an id means one chat only."""
    bridge, _channel, _ = _bridge(FakeService(_both("in the channel", "elsewhere")))
    assert [entry["content"] for entry in await bridge._entries("c2")] == ["Companion", "elsewhere"]  # noqa: SLF001


@pytest.mark.parametrize("marked", [{}, {"auto_title": False}])
async def test_a_title_that_is_not_marked_is_found_as_before(marked: dict[str, bool]) -> None:
    """Worked before as well: a service that does not say how a chat got its title has no automatic ones, and the newest chat wins."""
    newer, older = {"chat_id": "c2", "title": "Companion", **marked}, {"chat_id": "c1", "title": "Companion", **marked}
    responses = _chats((newer, [_said("you there?")]), (older, [_said("something else")]))
    bridge, _channel, _ = _bridge(FakeService(responses))
    assert [entry["content"] for entry in await bridge._entries("Companion")] == ["you there?"]  # noqa: SLF001
    assert await _asked_after_a_start(responses, "you there?") == []
    assert await _asked_when_the_service_is_back(responses, "you there?") == 0


# ---------------------------------------------------------------- /import


@pytest.mark.parametrize("chats", [(TYPED,), (TYPED, CHANNELS)])
async def test_import_finds_a_chat_by_the_title_that_its_first_message_gave_it(chats: tuple[dict[str, Any], ...]) -> None:
    """Worked before as well: the owner means the title that ``/chats`` shows, however the chat got it. The newest one, as ever."""
    messages = {TYPED["chat_id"]: [_said("Companion", 9), _said("elsewhere")], CHANNELS["chat_id"]: [_said("in the channel")]}
    bridge, channel, _ = _bridge(FakeService(_chats(*((chat, messages[chat["chat_id"]]) for chat in chats))), owner_user_id=OWNER_ID)
    answers: list[str] = []

    async def respond(text: str) -> None:
        answers.append(text)

    await bridge.import_chat(OWNER, "companion", channel, respond)
    (name, _kind, thread), = channel.threads
    assert name == "Companion" and thread.sent[:2] == ["**Ric:** Companion", "**Ric:** elsewhere"]
    assert answers == [f"Importing 2 messages into {thread.mention}."]
