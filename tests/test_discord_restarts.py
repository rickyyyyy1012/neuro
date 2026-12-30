"""What waits for its answer when the bot stops is found by the bot that starts next, and the bot promises no more than that.

Offline: everything is a fake.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

discord = pytest.importorskip("discord")

from discord_bot import bridge as bridge_module  # noqa: E402
from discord_bot import client as client_module  # noqa: E402
from discord_bot.bridge import ERROR_TEXT, KEPT  # noqa: E402
from discord_bot.handled import HANDLED_NAME, Handled  # noqa: E402
from discord_bot.messages import SERVICE_DOWN  # noqa: E402
from tests.test_discord_bot import CHANNEL_ID, OWNER_ID, FakeChannel, _bridge, _message, _reply  # noqa: E402
from tests.test_discord_missed import PHOTO, _answers, _new_bot, _no_service, _texts  # noqa: E402
from tests.test_discord_outages import _at, _nothing, _own  # noqa: E402

FOR_NOW = " I kept what you wrote for now: I'll read it once I can, or together with your next message, but a restart loses it."
GUEST_ID, THREAD_ID = 8, 77
ROLEPLAY = {"chat_id": "2026-01-01-0000", "title": "Pirates", "scenario_preview": "At sea"}


def _chat_with(*texts: str) -> dict[str, Any]:
    """What the service answers when the channel's chat has these messages of the user, written just now."""
    said = [{"ts": _at(0).isoformat(), "role": "user", "content": text} for text in texts]
    return {"/history/list": [{"chat_id": "c1", "title": "Companion"}], "/history/c1/messages": said}


# ------------------------------------------------------------ the mark


async def _found_after_a_newer_one(path: Path) -> tuple[Any, FakeChannel, Any, Any]:
    """The bot starts, and "late" is written and answered before the bot has looked for what it missed. Then it finds "early".

    Returns the bot, its channel and the two messages; "early" still waits for its answer.
    """
    channel = FakeChannel()
    early = _message("early", channel=channel, at=_at(3))  # while the bot was away
    channel.past = [early]
    bot = _new_bot(channel, Handled(path))
    bot.service.connect = _no_service  # so that nothing is looked for yet
    await bot.on_ready()
    late = _message("late", channel=channel, at=_at(1))
    channel.past.append(late)
    await bot.on_message(late)
    await _answers(bot)
    await bot._service_back()  # noqa: SLF001
    await asyncio.gather(*bot._catch_up_tasks)  # noqa: SLF001
    assert _texts(bot) == ["late", "early"]
    return bot, channel, early, late


async def test_a_message_that_is_found_after_a_newer_one_keeps_the_mark_behind_it(tmp_path: Path) -> None:
    path = tmp_path / HANDLED_NAME
    bot, _, early, late = await _found_after_a_newer_one(path)
    assert (Handled(path).get(CHANNEL_ID) or 0) < early.id
    await _answers(bot)  # of "early"
    await bot.close()
    assert Handled(path).get(CHANNEL_ID) == late.id


async def test_the_next_bot_asks_a_message_that_was_found_after_a_newer_one(tmp_path: Path) -> None:
    path = tmp_path / HANDLED_NAME
    bot, channel, early, _ = await _found_after_a_newer_one(path)
    await bot.close()  # before "early" has its answer
    again = _new_bot(channel, Handled(path))
    again.service.responses = _chat_with("late")  # it was answered, so the chat has it
    await again.on_ready()
    await again.close()
    assert _texts(again) == ["early"]
    assert (Handled(path).get(CHANNEL_ID) or 0) < early.id  # and it waits again


async def test_the_next_bot_asks_both_if_the_chat_has_neither(tmp_path: Path) -> None:
    path = tmp_path / HANDLED_NAME
    bot, channel, _, _ = await _found_after_a_newer_one(path)
    await bot.close()
    again = _new_bot(channel, Handled(path))
    await again.on_ready()
    await again.close()
    assert _texts(again) == ["early\nlate"]


async def test_the_mark_goes_on_to_what_was_dealt_with_behind_a_message_that_waited(tmp_path: Path) -> None:
    path, channel = tmp_path / HANDLED_NAME, FakeChannel()
    bot = _new_bot(channel, Handled(path))
    await bot.on_ready()
    for text in ("one", "two"):
        channel.past.append(_message(text, channel=channel, at=_at(1)))
        await bot.on_message(channel.past[-1])
    one, two = channel.past
    await _answers(bot)  # of "two" only
    assert Handled(path).get(CHANNEL_ID) == one.id - 1
    await bot.bridge.on_event(_reply(bot.service.sent[0]["request_id"], react=None))
    await bot.close()
    assert Handled(path).get(CHANNEL_ID) == two.id
    again = _new_bot(channel, Handled(path))
    await again.on_ready()
    await again.close()
    assert _texts(again) == []


async def test_a_message_that_waits_keeps_the_mark_behind_it(tmp_path: Path) -> None:
    """As it was before: in a channel in which nothing was missed, the next bot starts at the message that waits."""
    path, channel = tmp_path / HANDLED_NAME, FakeChannel()
    bot = _new_bot(channel, Handled(path))
    await bot.on_ready()
    for text in ("one", "two", "three"):
        channel.past.append(_message(text, channel=channel, at=_at(1)))
        await bot.on_message(channel.past[-1])
        if text != "two":
            await _answers(bot)
    await bot.close()
    assert Handled(path).get(CHANNEL_ID) == channel.past[0].id
    again = _new_bot(channel, Handled(path))
    await again.on_ready()
    await again.close()
    assert _texts(again) == ["two\nthree"]  # this chat has neither of them
    third = _new_bot(channel, Handled(path))
    third.service.responses = _chat_with("one", "three")
    await third.on_ready()
    await third.close()
    assert _texts(third) == ["two"]  # "three" came after it, but only "two" has no answer


async def test_a_photo_that_was_answered_with_a_text_after_it_is_not_asked_again(tmp_path: Path) -> None:
    """As it was before: for a message without words the bot can only guess, so one before an answered message is left alone."""
    path, channel = tmp_path / HANDLED_NAME, FakeChannel()
    channel.past = [_message("old", channel=channel, at=_at(300)), _own(channel, 299)]
    channel.past += [_message("", channel=channel, at=_at(3), attachments=(PHOTO,)),
                     _message("what is this?\nand is it safe?", channel=channel, at=_at(2))]
    Handled(path).mark(CHANNEL_ID, channel.past[0].id)
    bot = _new_bot(channel, Handled(path))
    entry = {"ts": _at(1).isoformat(), "role": "user", "content": "what is this?\nand is it safe?", "image": "True"}
    bot.service.responses = {"/history/list": [{"chat_id": "c1", "title": "Companion"}], "/history/c1/messages": [entry]}
    await bot.on_ready()
    await bot.close()
    assert bot.service.sent == [] and channel.sent == []


class _SlowChannel(FakeChannel):
    """A channel whose history answers only once ``gate`` is set, as a request to Discord takes a moment."""

    def __init__(self) -> None:
        super().__init__()
        self.gate, self.asked = asyncio.Event(), asyncio.Event()
        self.gate.set()

    async def history(self, *, limit: int | None) -> Any:
        self.asked.set()
        await self.gate.wait()
        for message in self.past[::-1][:limit]:
            yield message


async def test_a_message_that_comes_while_the_bot_looks_for_what_it_missed_keeps_the_mark_behind_it(tmp_path: Path) -> None:
    path, channel = tmp_path / HANDLED_NAME, _SlowChannel()
    channel.past = [_message("old", channel=channel, at=_at(300)), _own(channel, 299)]
    bot = _new_bot(channel, Handled(path))
    await bot.on_ready()
    channel.gate.clear()
    channel.asked.clear()
    await bot._service_back()  # noqa: SLF001  # the bot looks once more, and Discord takes its time
    await channel.asked.wait()
    late = _message("are you there?", channel=channel, at=_at(0))
    channel.past.append(late)  # Discord has it, and sends it as well
    live = asyncio.create_task(bot.on_message(late))
    await asyncio.sleep(0)
    bot.service.up = False  # away again before the message is asked
    channel.gate.set()
    await asyncio.gather(live, *bot._catch_up_tasks)  # noqa: SLF001
    assert channel.sent[-1] == SERVICE_DOWN + KEPT and (Handled(path).get(CHANNEL_ID) or 0) < late.id
    await bot.close()
    channel.past.append(_own(channel, 0, channel.sent[-1]))
    again = _new_bot(channel, Handled(path))
    await again.on_ready()
    await again.close()
    assert _texts(again) == ["are you there?"]


async def test_a_message_that_overtakes_a_slow_one_keeps_the_mark_behind_that(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_module, "IN_ORDER_S", 0.01)
    path, channel = tmp_path / HANDLED_NAME, FakeChannel()
    bot = _new_bot(channel, Handled(path))
    await bot.on_ready()
    read, takes = asyncio.Event(), bot._feature_takes  # noqa: SLF001

    async def slow_for_the_first(message: Any) -> bool:
        if message.clean_content == "one":
            await read.wait()  # as a big picture
        return await takes(message)

    bot._feature_takes = slow_for_the_first  # noqa: SLF001
    one, two = _message("one", channel=channel, at=_at(1)), _message("two", channel=channel, at=_at(1))
    channel.past += [one, two]
    first = asyncio.create_task(bot.on_message(one))
    await asyncio.sleep(0)
    await bot.on_message(two)  # it does not wait for ever
    await _answers(bot)
    assert _texts(bot) == ["two"] and (Handled(path).get(CHANNEL_ID) or 0) < one.id
    read.set()
    await first
    await _answers(bot)
    await bot.close()
    assert _texts(bot) == ["two", "one"] and Handled(path).get(CHANNEL_ID) == two.id


async def test_the_next_bot_reads_back_to_the_mark_however_much_was_posted_since(tmp_path: Path) -> None:
    path, channel = tmp_path / HANDLED_NAME, FakeChannel()
    bot = _new_bot(channel, Handled(path))
    await bot.on_ready()
    bot.service.up = False
    first = _message("call the dentist tomorrow", channel=channel, at=_at(30))
    channel.past.append(first)
    await bot.on_message(first)
    assert channel.sent == [SERVICE_DOWN + KEPT]
    channel.past.append(_own(channel, 30, channel.sent[-1]))
    for number in range(client_module.MISSED_MESSAGES):  # a guest writes, and the bot answers each time
        guest = _message(f"guest {number}", channel=channel, author_id=GUEST_ID, at=_at(29 - number))
        channel.past.append(guest)
        await bot.on_message(guest)
        channel.past.append(_own(channel, 29 - number, channel.sent[-1]))
    await bot.close()
    again = _new_bot(channel, Handled(path))
    await again.on_ready()
    await again.close()
    assert [text.split("\n")[-1] for text in _texts(again)] == ["call the dentist tomorrow"]  # after a note of how late it is


async def test_what_is_given_up_in_one_channel_is_all_kept_before_anything_is_posted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Discord makes new objects for the channels in a new session: two turns of one channel can have two of them."""
    monkeypatch.setattr(bridge_module, "SERVICE_LOST_S", 0.0)
    channel = FakeChannel()
    bot = _new_bot(channel)
    await bot.on_ready()
    again = FakeChannel(CHANNEL_ID)
    for text, where in (("one", channel), ("two", again)):
        await bot.on_message(_message(text, channel=where, at=_at(1)))
    bot.service.up = False
    bot.bridge.service_lost()
    await bot.bridge._lost_task  # noqa: SLF001
    kept = [turn.text for turn, _ in bot.bridge._unread.values()]  # noqa: SLF001
    await bot.close()
    assert kept == ["one\ntwo"] and len(channel.sent + again.sent) == 1


async def test_nothing_is_marked_in_a_roleplay_thread(tmp_path: Path) -> None:
    """As it was before: nothing is looked for there."""
    path, thread = tmp_path / HANDLED_NAME, FakeChannel(THREAD_ID)
    bot = _new_bot(FakeChannel(), Handled(path))
    bot.bridge.roleplays.add(THREAD_ID, **ROLEPLAY)
    await bot.on_ready()
    await bot.on_message(_message("ahoy", channel=thread))
    await _answers(bot)
    await bot.close()
    assert thread.sent == ["ok"] and not path.exists() and bot.bridge.handled.get(THREAD_ID) is None


# ---------------------------------------------- what the bot keeps itself


@pytest.mark.parametrize("away_from_the_start", [False, True])
async def test_the_next_bot_asks_what_was_kept_while_the_service_was_away(tmp_path: Path, away_from_the_start: bool) -> None:
    """As it was before, for the owner in a channel: with the mark behind the message, or without a mark at all."""
    path, channel = tmp_path / HANDLED_NAME, FakeChannel()
    channel.past = [_message("old", channel=channel, at=_at(300)), _own(channel, 299)]
    bot = _new_bot(channel, Handled(path))
    if away_from_the_start:
        bot.service.connect = _no_service
    await bot.on_ready()
    bot.service.up = False
    channel.past.append(_message("you there?", channel=channel, at=_at(2)))
    await bot.on_message(channel.past[-1])
    await bot.close()
    assert channel.sent == [SERVICE_DOWN + KEPT] and path.exists() != away_from_the_start
    channel.past.append(_own(channel, 2, channel.sent[0]))
    again = _new_bot(channel, Handled(path))
    await again.on_ready()
    await again.close()
    assert _texts(again) == ["you there?"]


@pytest.mark.parametrize(("said", "to_a_guest"), [
    (ERROR_TEXT["timeout"] + KEPT, False), (ERROR_TEXT["GeminiError"] + KEPT, False), (ERROR_TEXT["busy"] + FOR_NOW, True),
])
async def test_a_post_that_says_a_message_was_kept_is_no_answer(said: str, to_a_guest: bool) -> None:
    """In a channel without a mark, the bot's last post tells what was read."""
    channel = FakeChannel()
    channel.past = [_message("old", channel=channel, at=_at(300)), _own(channel, 299),
                    _message("you there?", channel=channel, at=_at(5))]
    if to_a_guest:
        channel.past.append(_message("me too", channel=channel, author_id=GUEST_ID, at=_at(4)))
    channel.past.append(_own(channel, 4, said))
    bot = _new_bot(channel)
    await bot.on_ready()
    await bot.close()
    assert _texts(bot) == ["you there?"]


# ------------------------------------------------------ what it promises


async def _gets_no_answer(who: str, how: str) -> tuple[Any, list[str]]:
    """The owner or a guest in the channel, or the owner in a roleplay thread, writes "hello", and no answer comes.

    ``how``: the service is away, it is gone again after it was asked twice, or it sends this error. Returns the bridge and
    what the bot posted there.
    """
    bridge, channel, service = _bridge(owner_user_id=OWNER_ID)
    service.send_voice_state = _nothing
    if who == "thread":
        channel = FakeChannel(THREAD_ID)
        bridge.roleplays.add(THREAD_ID, **ROLEPLAY)
    service.up = how != "away"
    await bridge.on_message(_message("hello", channel=channel, author_id=GUEST_ID if who == "guest" else OWNER_ID))
    if how == "gone":
        for _ in range(2):
            bridge.service_lost()
            await bridge.service_back()
    elif how != "away":
        await bridge.on_event({"type": "error", "error": how, "request_id": service.sent[0]["request_id"]})
    bridge.stop_all_typing()
    return bridge, channel.sent


def _first_words(how: str) -> str:
    return SERVICE_DOWN if how in ("away", "gone") else ERROR_TEXT.get(how, f"That didn't work ({how}).")


def test_the_second_sentence_stands_next_to_the_first() -> None:
    assert bridge_module.KEPT_FOR_NOW == FOR_NOW and KEPT[0] == FOR_NOW[0] == " "


@pytest.mark.parametrize("how", ["away", "gone", "busy", "timeout"])
@pytest.mark.parametrize("who", ["guest", "thread"])
async def test_what_no_bot_finds_again_is_kept_for_now_only(who: str, how: str) -> None:
    bridge, said = await _gets_no_answer(who, how)
    assert said == [_first_words(how) + FOR_NOW] and len(bridge._unread) == 1  # noqa: SLF001


@pytest.mark.parametrize("how", ["away", "gone", "busy", "timeout"])
async def test_what_the_next_bot_finds_again_is_kept(how: str) -> None:
    """As it was before, for the owner in a channel."""
    bridge, said = await _gets_no_answer("owner", how)
    assert said == [_first_words(how) + KEPT] and len(bridge._unread) == 1  # noqa: SLF001


@pytest.mark.parametrize("how", ["GeminiError", "GeminiRateLimitError", "BrainValidationError", "MissingAPIKeyError"])
@pytest.mark.parametrize("who", ["owner", "guest", "thread"])
async def test_what_the_brain_keeps_is_kept_for_everybody(who: str, how: str) -> None:
    """As it was before: the brain has it, not the bot."""
    bridge, said = await _gets_no_answer(who, how)
    assert said == [_first_words(how) + KEPT] and not bridge._unread  # noqa: SLF001


@pytest.mark.parametrize("how", ["unsupported_image_mime", "invalid_image", "image_too_large"])
async def test_a_picture_that_the_service_refuses_is_kept_by_nobody(how: str) -> None:
    bridge, said = await _gets_no_answer("owner", how)
    assert said == [_first_words(how)] and not bridge._unread  # noqa: SLF001


async def test_one_post_for_two_people_promises_what_is_true_for_both() -> None:
    bridge, channel, service = _bridge(owner_user_id=OWNER_ID)
    service.send_voice_state = _nothing
    for author_id in (OWNER_ID, GUEST_ID):
        await bridge.on_message(_message("hello", channel=channel, author_id=author_id))
    for _ in range(2):
        bridge.service_lost()
        await bridge.service_back()
    bridge.stop_all_typing()
    assert channel.sent == [SERVICE_DOWN + FOR_NOW] and len(bridge._unread) == 2  # noqa: SLF001
