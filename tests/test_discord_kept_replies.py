"""Replies that no bot was there for, and roleplays whose chat is gone. Offline."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

discord = pytest.importorskip("discord")

from discord_bot.bridge import ERROR_TEXT  # noqa: E402
from discord_bot.features import reminders as feature  # noqa: E402
from tests.test_discord_bot import CHANNEL_ID, FRIENDS_ID, OWNER_ID, FakeChannel, _bridge, _message, _reply, _two_channels  # noqa: E402
from tests.test_discord_missed import _new_bot, _texts  # noqa: E402
from tests.test_discord_outages import _at  # noqa: E402

THREAD_ID = 77


def _kept(channel_id: int | None) -> dict[str, Any]:
    return {**_reply("from-before-the-restart", react=None), "channel_id": channel_id}


async def test_a_kept_reply_goes_where_it_was_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    bridge, main, friends, _ = _two_channels()
    thread, found = FakeChannel(THREAD_ID), []
    bridge.roleplays.add(THREAD_ID, chat_id="2026-01-01-0000", title="Pirates", scenario_preview="At sea")

    async def find(channel_id: int) -> Any:
        found.append(channel_id)
        return thread if len(found) == 1 else None

    bridge.find_channel = find
    await bridge.on_event(_kept(FRIENDS_ID))
    assert (len(main.sent), len(friends.sent)) == (0, 1)
    for channel_id, posts in ((THREAD_ID, 0), (THREAD_ID, 1), (999, 2), (CHANNEL_ID, 3)):  # the thread is gone the second time
        event = {**_kept(channel_id), "request_id": f"r{posts}"}
        await bridge.on_event(event)
        assert len(main.sent) == posts
    assert len(thread.sent) == 1 and found == [THREAD_ID] * 2 and len(friends.sent) == 1


async def test_what_a_kept_reply_answers_is_not_asked_again() -> None:
    channel = FakeChannel()
    channel.past = [_message("one", channel=channel, at=_at(4)), _message("two", channel=channel, at=_at(3))]

    def entry(text: str, at: datetime) -> dict[str, str]:
        return {"ts": at.isoformat(), "role": "user", "content": text}

    for in_chat, asked in (("one\ntwo", []), ("one", ["two"]), ("nothing", ["one\ntwo"])):
        bot = _new_bot(channel)
        bot.service.responses = {"/history/list": [{"chat_id": "c1", "title": "Companion"}],
                                 "/history/c1/messages": [entry(in_chat, _at(2))]}
        await bot.on_ready()
        await bot.close()
        assert _texts(bot) == asked


async def test_an_empty_reply_only_ends_the_waiting() -> None:
    bridge, channel, service = _bridge(owner_user_id=OWNER_ID)
    await bridge.on_message(_message("hi", channel=channel))
    await bridge.on_event({**_reply(service.sent[0]["request_id"], react=None), "reply": ""})
    assert channel.sent == [] and not bridge._turns and not bridge._typing_tasks  # noqa: SLF001


async def test_a_roleplay_whose_chat_is_gone_promises_nothing() -> None:
    bridge, channel, service = _bridge()
    await bridge.on_message(_message("ahoy", channel=channel))
    await bridge.on_event({"type": "error", "error": "unknown_chat", "request_id": service.sent[0]["request_id"]})
    assert channel.sent == [ERROR_TEXT["unknown_chat"]] and not bridge._unread  # noqa: SLF001


async def test_the_owner_hears_once_that_reminders_are_damaged(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    made: list[Any] = []
    monkeypatch.setattr(feature, "register", lambda _bot, reminders, **_kw: made.append(reminders))
    (tmp_path / "reminders.json").write_text("{", encoding="utf-8")
    channel = FakeChannel()
    config: Any = SimpleNamespace(paths=SimpleNamespace(memory_dir=str(tmp_path)),
                                  reminders=SimpleNamespace(max_per_user=5, dm_option=True))
    for _ in range(2):  # a restart
        bot = _new_bot(channel)
        monkeypatch.setattr(bot, "get_channel", lambda _id: channel)
        feature.setup(bot, lambda: config)
        await made[-1]._say_damaged()  # noqa: SLF001
        await made[-1]._say_damaged()  # noqa: SLF001
    assert len(channel.sent) == 1 and "reminders.corrupt-" in channel.sent[0]
