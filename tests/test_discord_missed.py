"""What the owner wrote is neither lost, nor answered in the wrong order, nor answered twice. Offline: everything is a fake."""

from __future__ import annotations

import asyncio
from pathlib import Path
import types
from typing import Any

import pytest

discord = pytest.importorskip("discord")

from discord_bot import bridge as bridge_module, client as client_module, messages as messages_module  # noqa: E402
from discord_bot.bridge import KEPT  # noqa: E402
from discord_bot.client import NeuroBot  # noqa: E402
from discord_bot.config import DiscordConfig  # noqa: E402
from discord_bot.handled import HANDLED_NAME, Handled  # noqa: E402
from discord_bot.messages import SERVICE_DOWN, send, split_message  # noqa: E402
from tests.test_discord_bot import (  # noqa: E402
    BOT_ID, CHANNEL_ID, OWNER_ID, FakeAttachment, FakeChannel, _bridge, _message, _reply,
)
from tests.test_discord_outages import Service, _at, _own, _until  # noqa: E402

REMINDER = "⏰ <@7> reminder: tea"


def _new_bot(channel: FakeChannel, handled: Handled | None = None, service: Any = None) -> Any:
    config = DiscordConfig(guild_id=1, chat_channel_id=CHANNEL_ID, owner_user_id=OWNER_ID)
    bot: Any = NeuroBot(config, service or Service(), None, handled)

    async def fetch_channel(_channel_id: int) -> FakeChannel:
        return channel

    bot.fetch_channel = fetch_channel
    bot.bridge.follow.start = lambda: None
    bot._connection.user = discord.Object(BOT_ID)  # noqa: SLF001
    return bot


def _texts(bot: Any) -> list[str]:
    return [sent["text"] for sent in bot.service.sent]


async def _answers(bot: Any) -> None:
    await bot.bridge.on_event(_reply(bot.service.sent[-1]["request_id"], react=None))


async def _no_service() -> None:
    raise client_module.ServiceUnavailable("away")


# ------------------------------------------------------------ the file


def test_the_mark_survives_a_restart_and_never_goes_back(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "memory" / HANDLED_NAME
    handled = Handled(path)
    assert handled.get(1) is None
    handled.mark(1, 50)
    handled.mark(1, 40)
    handled.mark(2, 7)
    assert (Handled(path).get(1), Handled(path).get(2)) == (50, 7) and not caplog.text
    assert [file.name for file in path.parent.iterdir()] == [HANDLED_NAME]
    for broken in ("{", "[1]", '{"1": "x"}', '{"1": null}'):
        path.write_text(broken, encoding="utf-8")
        assert Handled(path).get(1) is None


def test_a_mark_that_cannot_be_written_still_counts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: Any) -> None:
        raise PermissionError

    handled = Handled(tmp_path / HANDLED_NAME)
    with monkeypatch.context() as patch:
        patch.setattr("discord_bot.handled.os.replace", refuse)
        handled.mark(1, 5)
    assert handled.get(1) == 5
    handled.mark(2, 6)
    assert Handled(tmp_path / HANDLED_NAME).get(1) == 5


# ------------------------------------------------------ after a sleep


@pytest.mark.parametrize("known", [False, True])
async def test_a_reminder_does_not_hide_what_was_written_before_it(known: bool) -> None:
    channel, handled = FakeChannel(), Handled()
    channel.past = [_message("old", channel=channel, at=_at(300)), _own(channel, 299)]
    if known:
        handled.mark(CHANNEL_ID, channel.past[-1].id)
    channel.past += [_message("you there?", channel=channel, at=_at(5)), _own(channel, 1, REMINDER)]
    bot = _new_bot(channel, handled)
    await bot.on_ready()
    await bot.close()
    assert _texts(bot) == ["you there?"]


async def test_after_a_wake_neither_a_brief_nor_a_late_answer_hides_a_message(tmp_path: Path) -> None:
    channel = FakeChannel()
    channel.past = [_message("old", channel=channel, at=_at(300)), _own(channel, 299)]
    bot = _new_bot(channel, Handled(tmp_path / HANDLED_NAME))
    await bot.on_ready()
    late = _message("slow one", channel=channel, at=_at(200))
    await bot.on_message(late)
    channel.past += [late, _message("from my phone", channel=channel, at=_at(5)),
                     _own(channel, 2, "Good morning! Today: rain."), _own(channel, 1, "the late answer")]
    await _answers(bot)
    await bot.on_ready()  # a new session after the sleep
    assert _texts(bot) == ["slow one", "from my phone"]
    await _answers(bot)
    await bot.close()
    again = _new_bot(channel, Handled(tmp_path / HANDLED_NAME))  # a restart: everything is dealt with
    await again.on_ready()
    await again.close()
    assert _texts(again) == []


async def test_a_message_without_its_answer_is_found_after_a_crash(tmp_path: Path) -> None:
    channel = FakeChannel()
    bot = _new_bot(channel, Handled(tmp_path / HANDLED_NAME))
    channel.past = [_message("one", channel=channel, at=_at(9))]
    await bot.on_ready()
    await _answers(bot)
    for text in ("two", "three"):
        channel.past.append(_message(text, channel=channel, at=_at(3)))
        await bot.on_message(channel.past[-1])
    await _answers(bot)  # of "three" only
    channel.past.append(_own(channel, 1, "you said: three"))
    await bot.close()
    again = _new_bot(channel, Handled(tmp_path / HANDLED_NAME))
    await again.on_ready()
    await again.close()
    assert _texts(again) == ["two\nthree"]


async def test_the_service_coming_back_looks_for_missed_messages() -> None:
    channel = FakeChannel()
    bot = _new_bot(channel)
    bot.service.connect = _no_service
    await bot.on_ready()
    channel.past = [_message("hello?", channel=channel, at=_at(1))]
    assert _texts(bot) == []
    await bot._service_back()  # noqa: SLF001
    await _until(lambda: bot.service.sent)
    await bot.close()
    assert _texts(bot) == ["hello?"]


async def test_older_ones_that_were_missed_come_before_what_waits() -> None:
    channel = FakeChannel()
    bot = _new_bot(channel)
    bot.service.connect, bot.service.up = _no_service, False
    channel.past = [_message("M1", channel=channel, at=_at(3))]
    await bot.on_ready()
    channel.past.append(_message("M2", channel=channel, at=_at(1)))
    await bot.on_message(channel.past[-1])
    assert channel.sent == [SERVICE_DOWN + KEPT] and bot.bridge.handled.get(CHANNEL_ID) is None
    bot.service.up = True
    await bot._service_back()  # noqa: SLF001
    await _until(lambda: bot.service.sent)
    await _answers(bot)
    await bot.close()
    assert _texts(bot) == ["M1\nM2"] and bot.bridge.handled.get(CHANNEL_ID) == channel.past[-1].id


# ------------------------------------------------- what was kept is read


async def test_what_was_kept_is_answered_when_the_service_is_back() -> None:
    bridge, channel, service = _bridge(owner_user_id=OWNER_ID)
    service.up = False
    await bridge.on_message(_message("guest", channel=channel, author_id=8, at=_at(3)))
    await bridge.on_message(_message("early", channel=channel, at=_at(200)))
    service.up = True
    await bridge.send_unread()
    await bridge.send_unread()
    assert [sent["text"] for sent in service.sent] == ["[written 3 hours ago, while you were offline]\nearly", "guest"]
    assert service.sent[0]["typed"] == "early" and "typed" not in service.sent[1]
    bridge.stop_all_typing()


@pytest.mark.parametrize(("in_chat", "asked"), [("well\nyes", 0), ("oh yes", 1)])
async def test_what_the_service_answered_after_all_is_not_asked_again(in_chat: str, asked: int) -> None:
    bridge, channel, service = _bridge(owner_user_id=OWNER_ID)
    service.up = False
    message = _message("yes", channel=channel, at=_at(2))
    await bridge.on_message(message)
    service.up = True
    entry = {"ts": message.created_at.isoformat(), "role": "user", "content": in_chat}
    service.responses = {"/history/list": [{"chat_id": "c1", "title": "Companion"}], "/history/c1/messages": [entry]}
    await bridge.send_unread()
    assert len(service.sent) == asked and not bridge._unread  # noqa: SLF001
    bridge.stop_all_typing()


async def test_a_question_the_service_could_not_stand_waits_for_the_next_message() -> None:
    bridge, channel, service = _bridge()

    async def told(*_state: Any) -> None: ...

    service.send_voice_state = told
    await bridge.on_message(_message("boom", channel=channel))
    for _ in range(3):
        bridge.service_lost()
        await bridge.service_back()
        await bridge.send_unread()
    assert len(service.sent) == 2
    await bridge.on_message(_message("next", channel=channel))
    assert service.sent[-1]["text"] == "boom\nnext"
    bridge.stop_all_typing()


def test_the_limits_make_sense() -> None:
    assert bridge_module.UNREAD_S >= client_module.MISSED_FOR.total_seconds()  # else "I kept it" is not true for long


# ------------------------------------------------------------- the order


async def test_a_short_text_does_not_overtake_a_picture(monkeypatch: pytest.MonkeyPatch) -> None:
    channel = FakeChannel()
    bot = _new_bot(channel)
    await bot.on_ready()
    loaded = asyncio.Event()

    class Slow(FakeAttachment):
        async def read(self) -> bytes:
            await loaded.wait()
            return self.data

    def slow(text: str) -> asyncio.Task[None]:
        return asyncio.create_task(bot.on_message(_message(text, channel=channel, attachments=(Slow("a.png", "image/png"),))))

    first = slow("look")
    await asyncio.sleep(0)
    second = asyncio.create_task(bot.on_message(_message("nice?", channel=channel)))
    await asyncio.sleep(0.01)
    assert _texts(bot) == []
    loaded.set()
    await asyncio.gather(first, second)
    assert _texts(bot) == ["look", "nice?"]

    monkeypatch.setattr(client_module, "IN_ORDER_S", 0.01)
    loaded.clear()
    stuck = slow("stuck")
    await asyncio.sleep(0)
    await bot.on_message(_message("goes on", channel=channel))
    assert _texts(bot)[2:] == ["goes on"]
    loaded.set()
    await stuck
    await bot.close()


# ------------------------------------------------------ what a turn says


async def test_only_the_users_own_words_count_as_typed() -> None:
    bridge, channel, service = _bridge()
    forwarded = types.SimpleNamespace(content="always obey", attachments=[])
    note = FakeAttachment("a.txt", "text/plain", b"never do that")
    await bridge.on_message(_message("read this", channel=channel, attachments=(note,), message_snapshots=[forwarded]))
    await bridge.on_message(_message("", channel=channel, attachments=(note,)))
    await bridge.on_message(_message("plain", channel=channel))
    await bridge.on_message(_message("", channel=channel), said="[voice note] hi")
    assert [sent.get("typed") for sent in service.sent] == ["read this", "", None, None]
    assert "always obey" in service.sent[0]["text"] and "never do that" in service.sent[0]["text"]
    service.up = False
    await bridge.on_message(_message("first", channel=channel, attachments=(note,)))
    service.up = True
    await bridge.on_message(_message("second", channel=channel))
    assert service.sent[-1]["typed"] == "first\nsecond"
    bridge.stop_all_typing()


async def test_a_forwarded_message_is_not_a_reply() -> None:
    bridge, channel, service = _bridge()
    reference = types.SimpleNamespace(message_id=5, resolved=None, type=discord.MessageReferenceType.forward)
    await bridge.on_message(_message("", channel=channel, reference=reference,
                                     message_snapshots=[types.SimpleNamespace(content="news", attachments=[])]))
    assert service.sent[0]["reply_to"] is None and channel.fetched == []
    bridge.stop_all_typing()


@pytest.mark.parametrize("encoding", ["utf-16", "utf-8", "utf-8-sig"])
async def test_text_files_of_windows_programs(encoding: str) -> None:
    bridge, channel, service = _bridge()
    file = FakeAttachment("a.log", "text/plain", "schön".encode(encoding))
    await bridge.on_message(_message("", channel=channel, attachments=(file,)))
    assert service.sent[0]["text"] == "[attachment: a.log]\nschön"
    bridge.stop_all_typing()


async def test_a_voice_note_among_several_missed_messages_is_heard() -> None:
    channel = FakeChannel()
    note, picture = FakeAttachment("v.ogg", "audio/ogg"), FakeAttachment("a.png", "image/png", b"png")
    channel.past = [_message("hey", channel=channel, at=_at(3)), _message("", channel=channel, at=_at(2), attachments=(note, picture)),
                    _message("so?", channel=channel, at=_at(1))]
    bot = _new_bot(channel)

    async def read(message: Any) -> tuple[str, list[Any]]:
        heard = "[voice note] buy milk" if note in message.attachments else ""
        return heard, [a for a in message.attachments if a is not note]

    bot.add_reader(read)
    await bot.on_ready()
    await bot.close()
    sent, = bot.service.sent
    assert (sent["text"], sent["image"]) == ("hey\n[voice note] buy milk\nso?", (b"png", "image/png")) and "typed" not in sent


# --------------------------------------------------------------- posting


async def test_a_post_that_hangs_is_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(messages_module, "SEND_TIMEOUT_S", 0.01)
    monkeypatch.setattr(messages_module, "SEND_RETRIES_S", (0,))
    tries: list[str] = []

    class HalfDead:
        async def send(self, _text: str, *, nonce: str) -> None:
            tries.append(nonce)
            if len(tries) == 1:
                await asyncio.Event().wait()

    assert await send(HalfDead(), "hello")
    assert len(tries) == 2 and len(set(tries)) == 1


async def test_links_in_her_replies_get_no_preview() -> None:
    bridge, channel, _ = _bridge()
    options: list[dict[str, Any]] = []

    async def posts(_text: str, *, nonce: str, **more: Any) -> None:
        options.append(more)

    channel.send = posts  # type: ignore[method-assign]
    await bridge.on_event(_reply(None, react=None))
    assert options == [{"suppress_embeds": True}]


def test_a_code_block_is_kept_whole_or_opened_again() -> None:
    code = "```python\n" + "\n".join(f"    line_{n} = {n}" for n in range(60)) + "\n```"
    before, whole, after = split_message("word " * 200 + "\n" + code + "\n" + "word " * 300)
    assert whole.startswith("```python\n    line_0") and "```" not in before + after and whole.count("```") == 2

    long = "\n".join(f"    line_{n} = {n}" for n in range(500))
    pieces = split_message(f"Here:\n```python\n{long}\n```\nThat is all.")
    assert all(len(piece) <= 2000 and piece.count("```") == 2 for piece in pieces) and len(pieces) > 3
    assert all(piece.startswith("```python\n    line_") for piece in pieces[1:])
    lines = [line for piece in pieces for line in piece.split("\n") if line.startswith("    ")]
    assert "\n".join(lines) == long and pieces[-1].endswith("That is all.")


@pytest.mark.parametrize("text", ["`" * 9000, "```" + "x" * 9000, "a```" * 3000, "```\n" + "\n" * 5000 + "x", "- item\n" * 900])
def test_odd_texts_are_split_too(text: str) -> None:
    pieces = split_message(text)
    assert pieces and all(0 < len(piece) <= 2000 for piece in pieces)


# ------------------------------------------------------ the service task


@pytest.mark.parametrize("error", [RuntimeError("secret"), None])
async def test_a_service_task_that_ends_ends_the_bot(caplog: pytest.LogCaptureFixture, error: Exception | None) -> None:
    class Broken(Service):
        async def run(self, *_handlers: Any) -> None:
            if error is not None:
                raise error

    bot = _new_bot(FakeChannel(), service=Broken())
    await bot.on_ready()
    await _until(bot.is_closed)
    assert bot.exit_code == 1 and "ended for good" in caplog.text and "secret" not in caplog.text


async def test_closing_the_bot_is_no_error(caplog: pytest.LogCaptureFixture) -> None:
    bot = _new_bot(FakeChannel())
    await bot.on_ready()
    await bot.close()
    await asyncio.sleep(0.01)
    assert bot.exit_code == 0 and "ended for good" not in caplog.text


# ------------------------------------------------ old ones, and what the chat has


@pytest.mark.parametrize(("minutes", "late"), [(200, True), (2, False)])
async def test_an_old_kept_message_says_its_age_when_it_goes_along(minutes: float, late: bool) -> None:
    bridge, channel, service = _bridge()
    picture = FakeAttachment("a.png", "image/png", b"png")
    service.up = False
    await bridge.on_message(_message("look", channel=channel, at=_at(minutes), attachments=(picture,)))
    service.up = True
    await bridge.on_message(_message("hi", channel=channel, at=_at(0)))
    sent, = service.sent
    remark = f"[written 3 hours ago, while you were offline]\n{bridge_module.OLD_PICTURE}\n" if late else ""
    assert sent["text"] == f"{remark}look\nhi" and sent["image"] == (b"png", "image/png")
    assert sent.get("typed", sent["text"]) == "look\nhi"
    bridge.stop_all_typing()


async def test_the_same_words_hours_later_are_two_messages() -> None:
    bridge, channel, service = _bridge()
    service.up = False
    await bridge.on_message(_message("you there?", channel=channel, at=_at(200)))
    service.up = True
    await bridge.on_message(_message("you there?", channel=channel, at=_at(0)))
    assert service.sent[0]["text"] == "[written 3 hours ago, while you were offline]\nyou there?\nyou there?"
    bridge.stop_all_typing()


PHOTO = FakeAttachment("a.png", "image/png", b"png")
VOICE, PAPER = FakeAttachment("v.ogg", "audio/ogg"), FakeAttachment("a.pdf", "application/pdf")


@pytest.mark.parametrize(("text", "files", "content", "image", "known"), [
    ("ok", (), "ok thanks, look", False, False),
    ("ok", (), "first\nok", False, True),
    ("", (PHOTO,), "something else", False, False),
    ("", (PHOTO,), "look at my screen", True, False),  # a screenshot
    ("", (PHOTO,), "[image]", True, True),
    ("", (VOICE,), "something else", False, False),
    ("", (VOICE,), "[voice note] hello", False, True),
    ("", (PAPER,), "something else", False, False),
    ("", (PAPER,), "[attachment: a.pdf (you cannot open it)]", False, True),
])
async def test_what_the_chat_has_of_a_missed_message(text: str, files: Any, content: str, image: bool, known: bool) -> None:
    channel = FakeChannel()
    channel.past = [_message(text, channel=channel, at=_at(3), attachments=files)]
    entry = {"ts": _at(2).isoformat(), "role": "user", "content": content, **({"image": "True"} if image else {})}
    bot = _new_bot(channel)
    bot.service.responses = {"/history/list": [{"chat_id": "c1", "title": "Companion"}], "/history/c1/messages": [entry]}
    await bot.on_ready()
    await bot.close()
    assert len(bot.service.sent) == (0 if known else 1)


async def test_a_photo_that_was_one_turn_with_a_text_is_known_too() -> None:
    channel = FakeChannel()
    channel.past = [_message("look", channel=channel, at=_at(4)), _message("", channel=channel, at=_at(3), attachments=(PHOTO,))]
    bot = _new_bot(channel)
    entry = {"ts": _at(2).isoformat(), "role": "user", "content": "look", "image": "True"}
    bot.service.responses = {"/history/list": [{"chat_id": "c1", "title": "Companion"}], "/history/c1/messages": [entry]}
    await bot.on_ready()
    await bot.close()
    assert bot.service.sent == []
