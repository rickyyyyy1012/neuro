"""A chat that took its title from its first message is not the chat that a Discord channel finds by that title.

Offline: a canned model, the real brain and history, a service on loopback, everything in temporary folders.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any

import aiohttp

from core.brain import CompanionBrain
from core.companion_service import CompanionService
from core.config import AppConfig, PathsSection
from core.fakes import FakeBrain, FakeTTS
from core.features.backups_view import describe_chat, parse_chat
from core.history import DEFAULT_TITLE, ChatHistory

START = datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc)
CHANNEL = "Companion"  # the title that ``[discord] active_chat_id`` and a channel name by default


class _Model:
    """Gives every turn the same answer."""

    async def generate_json(
        self, system_instruction: Any, contents: Any, schema: Any, image: Any = None, *, source: str = "chat",
    ) -> dict[str, Any]:
        return {"reply": "noted", "mood_delta": {"energy": 0.0, "mischief": 0.0}, "new_memory": None}


def _history(tmp_path: Path) -> ChatHistory:
    """A history whose clock goes on a minute each time it is asked, so every chat and message is later than the one before."""
    ticks = iter(START + timedelta(minutes=n) for n in range(10_000))
    return ChatHistory(tmp_path / "history", clock=lambda: next(ticks))


def _config(tmp_path: Path) -> AppConfig:
    return AppConfig(paths=PathsSection(memory_dir=str(tmp_path / "memory"), requests_log=str(tmp_path / "requests.jsonl")))


def _brain(tmp_path: Path, history: ChatHistory) -> CompanionBrain:
    return CompanionBrain(_config(tmp_path), _Model(), history, mood_path=tmp_path / "memory" / "mood.json", clock=lambda: START)


async def _names_itself(brain: CompanionBrain, first_message: str = CHANNEL) -> str:
    """A new chat, as the terminal or the desktop app makes one, and the first thing that is said in it."""
    chat = brain.history.create_chat()
    await brain.companion_turn(first_message, chat_id=chat)
    return chat


def _first_line(history: ChatHistory, chat: str) -> dict[str, Any]:
    return json.loads((history.base_dir / f"{chat}.jsonl").read_bytes().split(b"\n")[0])


def _said(history: ChatHistory, chat: str) -> list[str]:
    return [message["content"] for message in history.load_messages(chat) if message["role"] == "user"]


@asynccontextmanager
async def _service(tmp_path: Path, history: ChatHistory) -> AsyncIterator[Callable[[str], Any]]:
    """A running service on ``history``, as a function that asks it for a path."""
    server = CompanionService(_config(tmp_path), FakeBrain(), FakeTTS(), history=history)
    base = f"http://127.0.0.1:{await server.start(port=0, background=False)}"

    async def get(path: str) -> Any:
        async with session.get(base + path, params={"token": server.token}) as answer:
            assert answer.status == 200
            return await answer.json()

    try:
        async with aiohttp.ClientSession() as session:
            yield get
    finally:
        await server.stop()


# ------------------------------------------------------------ the channel's chat


async def test_a_chat_that_begins_with_the_channels_title_does_not_take_the_channel(tmp_path: Path) -> None:
    history = _history(tmp_path)
    brain = _brain(tmp_path, history)
    await brain.companion_turn("good morning", chat_id=CHANNEL, input_source="discord")
    channel = history.find_titled(CHANNEL)
    assert channel is not None

    other = await _names_itself(brain)
    assert other != channel and history.get_chat(other).title == CHANNEL  # it still shows the title it took

    assert history.find_titled(CHANNEL) == channel and history.find_chat(CHANNEL) == channel
    assert brain.companion_chat_id() == channel
    await brain.companion_turn("are you there?", chat_id=CHANNEL, input_source="discord")
    assert _said(history, channel) == ["good morning", "are you there?"]
    assert _said(history, other) == [CHANNEL]
    assert await brain.record_turns(CHANNEL, [{"role": "user", "content": "/mood"}], {"id": "", "name": "", "is_owner": True}) == 1
    assert _said(history, channel)[-1] == "/mood"


async def test_the_channel_gets_a_chat_of_its_own_when_another_already_named_itself_so(tmp_path: Path) -> None:
    history = _history(tmp_path)
    brain = _brain(tmp_path, history)
    other = await _names_itself(brain)
    assert history.find_titled(CHANNEL) is None and history.find_chat(CHANNEL) is None
    # No chat is made for turns without a model call: to them the channel has none yet.
    assert await brain.record_turns(CHANNEL, [{"role": "user", "content": "/mood"}], {"id": "", "name": "", "is_owner": True}) is None

    await brain.companion_turn("good morning", chat_id=CHANNEL, input_source="discord")
    channel = history.find_titled(CHANNEL)
    assert channel is not None and channel != other and "auto_title" not in _first_line(history, channel)
    await brain.companion_turn("are you there?", chat_id=CHANNEL, input_source="discord")
    assert _said(history, channel) == ["good morning", "are you there?"]
    assert _said(history, other) == [CHANNEL]
    assert brain.companion_chat_id() == channel


# ------------------------------------------------------------------ the mark


async def test_a_title_that_was_given_on_purpose_is_found(tmp_path: Path) -> None:
    history = _history(tmp_path)
    reader = ChatHistory(history.base_dir)  # another program, such as the terminal next to the service
    chat = await _names_itself(_brain(tmp_path, history), "What should I cook tonight?")
    title = "What should I cook tonight?"
    assert _first_line(history, chat)["auto_title"] is True and history.get_chat(chat).auto_title
    assert history.find_titled(title) is None and reader.find_titled(title) is None

    history.set_title(chat, title)  # the same words, but chosen now
    assert "auto_title" not in _first_line(history, chat) and not history.get_chat(chat).auto_title
    assert history.find_titled(title) == chat and reader.find_chat(title) == chat

    history.append(chat, "user", "And tomorrow?")  # a later message changes neither the title nor the mark
    assert _first_line(history, chat)["title"] == title and "auto_title" not in _first_line(history, chat)

    renamed = await _names_itself(_brain(tmp_path, history), "hello there")
    history.update_title(renamed, "Cooking")
    assert "auto_title" not in _first_line(history, renamed) and history.find_titled("Cooking") == renamed
    assert history.find_titled("hello there") is None


def test_a_chat_without_the_mark_is_found_as_before(tmp_path: Path) -> None:
    """What is kept, and was so before titles were marked: a chat from then, and one that got its title when it was made."""
    history = _history(tmp_path)
    history.base_dir.mkdir()
    old = "2026-12-01-0900"
    (history.base_dir / f"{old}.jsonl").write_text(
        json.dumps({"type": "meta", "id": old, "title": CHANNEL, "created_at": "2026-12-01T09:00:00+00:00"}) + "\n"
        + json.dumps({"ts": "2026-12-01T09:00:05+00:00", "role": "user", "content": CHANNEL}) + "\n",
        encoding="utf-8",
    )
    assert history.find_titled(CHANNEL) == old and history.find_chat(CHANNEL) == old

    made = history.create_chat("Friends")
    history.append(made, "user", "Friends")
    assert "auto_title" not in _first_line(history, made) and history.find_titled("Friends") == made

    untitled = history.create_chat()  # nothing was said in it yet
    assert "auto_title" not in _first_line(history, untitled) and history.find_titled(DEFAULT_TITLE) == untitled
    history.append(untitled, "user", "  ", image=True)  # a picture without a word gives no title
    assert "auto_title" not in _first_line(history, untitled) and history.find_titled(DEFAULT_TITLE) == untitled
    history.append(untitled, "user", "look at this")
    assert _first_line(history, untitled)["auto_title"] is True and history.find_titled("look at this") is None


async def test_the_first_line_of_a_marked_chat_reads_as_before(tmp_path: Path) -> None:
    history = _history(tmp_path)
    chat = await _names_itself(_brain(tmp_path, history), "hello  there")
    raw = (history.base_dir / f"{chat}.jsonl").read_bytes()
    first, _newline, messages = raw.partition(b"\n")
    assert json.loads(first)["auto_title"] is True

    meta = history.get_meta(chat)
    assert (meta["type"], meta["id"], meta["title"]) == ("meta", chat, "hello there")
    assert datetime.fromisoformat(meta["created_at"]) == START
    assert history.roleplay_scenario(chat) is None  # a normal chat, not a roleplay
    assert history.load_messages(chat) == [{"role": "user", "content": "hello  there"}, {"role": "assistant", "content": "noted"}]
    info = history.get_chat(chat)
    assert (info.title, info.message_count, info.created_at) == ("hello there", 2, START)

    seen = parse_chat(raw)  # as the backups page reads a chat file
    assert (seen.title, seen.roleplay, len(seen.messages)) == ("hello there", False, 2)
    assert describe_chat(chat, seen)["title"] == "hello there"

    history.set_title(chat, "Greetings")  # only the first line changes
    assert (history.base_dir / f"{chat}.jsonl").read_bytes().partition(b"\n")[2] == messages

    roleplay = history.create_roleplay_chat("Pirates", "At sea.")
    history.append(roleplay, "user", "Pirates")
    assert history.roleplay_scenario(roleplay) == "At sea." and "auto_title" not in _first_line(history, roleplay)


# ---------------------------------------------------------------- the service


async def test_the_list_of_chats_says_which_titles_are_automatic(tmp_path: Path) -> None:
    history = _history(tmp_path)
    brain = _brain(tmp_path, history)
    await brain.companion_turn("good morning", chat_id=CHANNEL, input_source="discord")
    channel = history.find_titled(CHANNEL)
    automatic = await _names_itself(brain)
    renamed = await _names_itself(brain, "hello there")
    history.set_title(renamed, "Greetings")
    empty = history.create_chat()
    roleplay = history.create_roleplay_chat("Pirates", "At sea.")

    async with _service(tmp_path, history) as get:
        chats = {chat["chat_id"]: chat for chat in await get("/history/list")}
        assert all(set(chat) == {"chat_id", "title", "auto_title", "updated_at", "message_count"} for chat in chats.values())
        assert {chat_id: chat["auto_title"] for chat_id, chat in chats.items()} == {
            channel: False, automatic: True, renamed: False, empty: False, roleplay: False,
        }
        assert chats[automatic]["title"] == chats[channel]["title"] == CHANNEL


async def test_the_status_names_the_channels_chat_whichever_came_first(tmp_path: Path) -> None:
    first, second = tmp_path / "channel first", tmp_path / "channel second"

    history = _history(first)
    brain = _brain(first, history)
    await brain.companion_turn("good morning", chat_id=CHANNEL, input_source="discord")
    channel = history.find_titled(CHANNEL)
    await _names_itself(brain)
    async with _service(first, history) as get:
        status = await get("/status")
        assert status["active_chat"] == {"chat_id": channel, "title": CHANNEL} and status["chats_count"] == 2
        assert brain.companion_chat_id() == channel

    history = _history(second)
    brain = _brain(second, history)
    other = await _names_itself(brain)
    async with _service(second, history) as get:
        status = await get("/status")
        assert status["active_chat"] == {"chat_id": None, "title": CHANNEL} and status["chats_count"] == 1
        channel = brain.companion_chat_id()  # the first turn without a chat makes it
        assert channel != other
        assert (await get("/status"))["active_chat"] == {"chat_id": channel, "title": CHANNEL}
        history.set_title(other, CHANNEL)  # now it was named so on purpose
        history.append(other, "assistant", "still here")  # and it is the more recent one of the two
        assert (await get("/status"))["active_chat"]["chat_id"] == other == brain.companion_chat_id()
