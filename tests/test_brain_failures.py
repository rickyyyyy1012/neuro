"""What can go wrong around a turn of the owner without costing them the reply, or a note that has nothing to do with it.

Offline: a scripted model, and a memory with made-up vectors in a temporary folder.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from typing import Any

import pytest

from core.brain import WEB_ANSWER, CompanionBrain
from core.config import AppConfig
from core.history import ChatHistory
from core.learned import Learned
from core.memory import MemoryStore

NOW = datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc)
POINT = "The user wants a laptop."
QUESTION = "How was the trip to Lisbon?"
ASKED = f"Fine. {QUESTION}"
SAID = "ugh. don't call me champ, ok?"
LESSON = "Do not call them champ."
CORRECTION = {"their_words": "don't call me champ", "lesson": LESSON}


class Model:
    def __init__(self) -> None:
        self.reply = "Fine."
        self.correction: dict[str, str] | None = None
        self.systems: list[str] = []

    async def generate_json(self, system: str, *_a: Any, **_kw: Any) -> Any:
        self.systems.append(system)
        return {"reply": self.reply, "mood_delta": {}, "new_memory": None, "correction": self.correction, "react": None}

    generate_json_with_tools = generate_json


class WebTools:
    """A turn that searched the web."""

    def declarations(self, _caller: Any) -> list[Any]:
        return []

    def already_done(self, _caller: Any) -> str:
        return ""

    def read_the_web(self, _turn_id: str) -> bool:
        return True


class World:
    def __init__(self, folder: Path) -> None:
        self.config = AppConfig()  # summaries and reflection are on
        self.memory = MemoryStore(self.config, embedder=lambda _text: [1.0, 0.0], embedding_dim=2, base_dir=folder)
        self.learned = self.memory.learned
        self.model = Model()
        self.history = ChatHistory(folder / "history", clock=lambda: NOW)
        self.brain = CompanionBrain(self.config, self.model, self.history, self.memory, mood_path=self.memory.memory_dir / "mood.json",
                                    schema=object(), clock=lambda: NOW)
        self.chat = self.brain.companion_chat_id()

    async def say(self, text: str) -> str:
        """A turn of the owner, typed in Discord."""
        return (await self.brain.companion_turn(text, self.chat, input_source="discord")).reply

    def messages(self) -> list[str]:
        return [message["content"] for message in self.history.load_messages(self.chat)]


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path)
    yield made
    made.memory.close()


# ------------------------------------------------------- old conversations

# What the notes on old conversations ask the memory, and how that fails: the database, and the embedding model.
SEARCHES: dict[str, Exception] = {
    "forgotten_episode_points": sqlite3.OperationalError("database is locked"),
    "episode_points": RuntimeError("no embedding model"),
}


@pytest.mark.parametrize("search", SEARCHES)
async def test_a_failed_search_for_old_conversations_does_not_cost_the_reply(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], search: str,
) -> None:
    def broken(*_a: Any, **_kw: Any) -> Any:
        raise SEARCHES[search]

    at = (NOW - timedelta(days=1)).isoformat()
    world.learned.add_episode({"chat_id": "other", "start": at, "end": at, "exchanges": 5, "points": [POINT]})
    assert await world.say("which laptop was it?") == "Fine."
    assert "[Earlier conversations]" in world.model.systems[0] and f"- yesterday, 18:00: {POINT}" in world.model.systems[0]

    with monkeypatch.context() as patch:
        patch.setattr(MemoryStore, search, broken)
        # Twice, because such a failure usually lasts.
        assert [await world.say("and what did it cost?"), await world.say("hello?")] == ["Fine.", "Fine."]
    assert world.messages() == ["which laptop was it?", "Fine.", "and what did it cost?", "Fine.", "hello?", "Fine."]
    assert not any("[Earlier conversations]" in system for system in world.model.systems[1:])
    warned = capsys.readouterr().err
    assert warned.count(f"brain warning: could not search the old conversations ({type(SEARCHES[search]).__name__})\n") == 2
    assert not any(text in warned for text in (*world.messages(), str(SEARCHES[search])))  # neither their words nor the error's

    assert await world.say("so?") == "Fine." and POINT in world.model.systems[-1]  # the search works again


# ------------------------------------------------------------ notes for later

# What a turn of the owner leaves behind, in the order it is written, by the method of ``Learned`` that writes it: what a
# warning calls it, and whether it is there. Nothing is written after the last, so it can cost no other note: it is here so that
# it stays guarded and named like the others.
NOTES: dict[str, tuple[str, Callable[[Learned], bool]]] = {
    "answered": ("her questions", lambda learned: learned.curiosity() == {}),  # she has asked it, so it is gone
    "log_turn": ("the exchange for the summary", lambda learned: [turn["user"] for turn in learned.waiting_turns("owner")] == [SAID]),
    "log_exchange": ("the exchange for the episodes", lambda learned: [item["user"] for item in learned.waiting_exchanges()] == [SAID]),
    "change_lessons": ("the lesson", lambda learned: learned.lessons() == learned.corrections() == [LESSON]),
    "log_for_reflection": (
        "the exchange for the reflection", lambda learned: [turn["user"] for turn in learned.waiting_reflection()] == [SAID]),
}


def in_use(*_a: Any, **_kw: Any) -> None:
    """On Windows, what a file does that a backup, an editor or a virus scanner has open at this moment."""
    raise PermissionError("in use by another program")


@pytest.fixture
def corrected(world: World) -> World:
    """She asks what she wanted to know, and the owner tells her how to talk: a turn that leaves every kind of note."""
    world.learned.write_curiosity({"owner": [QUESTION]})
    world.model.reply, world.model.correction = ASKED, CORRECTION
    return world


@pytest.mark.parametrize("lost", NOTES)
async def test_a_note_that_cannot_be_written_does_not_cost_the_others(
    corrected: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], lost: str,
) -> None:
    monkeypatch.setattr(Learned, lost, in_use)
    assert await corrected.say(SAID) == ASKED
    written = {name: there(corrected.learned) for name, (_what, there) in NOTES.items()}
    assert written == {name: name != lost for name in NOTES}
    warned = capsys.readouterr().err
    assert warned.count(f"brain warning: could not note {NOTES[lost][0]} (PermissionError)\n") == warned.count("could not note") == 1
    assert SAID not in warned and "in use by another program" not in warned  # neither their words nor the error's


async def test_a_lesson_that_cannot_be_written_as_text_costs_that_note_only(
    corrected: World, capsys: pytest.CaptureFixture[str]
) -> None:
    """Half an emoji from the model is no UTF-8: that is a ValueError, where a file in use is an OSError."""
    corrected.model.correction = {**CORRECTION, "lesson": "Do not call them champ \ud83d."}
    assert await corrected.say(SAID) == ASKED
    learned = corrected.learned
    assert (learned.lessons(), [turn["user"] for turn in learned.waiting_reflection()]) == ([], [SAID])
    assert "brain warning: could not note the lesson (UnicodeEncodeError)\n" in capsys.readouterr().err


async def test_what_a_web_page_says_is_not_noted_when_the_first_note_fails(
    corrected: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Learned, "answered", in_use)
    corrected.brain.tools = WebTools()  # type: ignore[assignment]
    assert await corrected.say(SAID) == ASKED
    learned = corrected.learned
    assert [turn["neuro"] for turn in learned.waiting_turns("owner")] == [WEB_ANSWER]
    assert [item["neuro"] for item in learned.waiting_exchanges()] == [WEB_ANSWER]
    assert (learned.lessons(), learned.waiting_reflection()) == ([], [])  # as after any turn with a web page in it


# ------------------------------------------------------ the most important facts

PEANUTS = "The user is allergic to peanuts."


async def test_the_most_important_facts_do_not_need_the_search(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    def broken(*_a: Any, **_kw: Any) -> Any:
        raise RuntimeError("no embedding model")

    world.memory.add_fact(PEANUTS)
    world.memory.connection.execute("UPDATE memory_entries SET importance = 5")
    world.memory.add_fact("The user likes tea.")

    async def facts() -> str:
        return " ".join((await world.brain._facts("what should i cook?", "owner", NOW))[0])

    assert PEANUTS in await facts() and "tea" in await facts()
    with monkeypatch.context() as patch:
        patch.setattr(MemoryStore, "retrieve", broken)
        assert PEANUTS in await facts() and "tea" not in await facts()
        assert "could not search the memory (RuntimeError)" in capsys.readouterr().err
    with monkeypatch.context() as patch:
        patch.setattr(MemoryStore, "core_facts", broken)
        assert "tea" in await facts()  # and the other way round


# ------------------------------------------------------- the memories behind a reply


async def test_a_reply_says_which_memories_she_had_before_her(world: World) -> None:
    peanuts = world.memory.add_fact(PEANUTS)
    world.memory.connection.execute("UPDATE memory_entries SET importance = 5")
    tea = world.memory.add_fact("The user likes tea.")
    result = await world.brain.companion_turn("what should i cook?", world.chat, input_source="discord")
    known = {"found": sorted([peanuts, tea])}  # both are like the question here, and what was found is not said twice
    assert {key: sorted(ids) for key, ids in result.memories.items()} == known
    said, answered = world.history.load_entries(world.chat)[-2:]
    assert "memories" not in said and answered["memories"] == result.memories


async def test_what_is_always_there_is_told_from_what_was_found(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    peanuts = world.memory.add_fact(PEANUTS)
    world.memory.connection.execute("UPDATE memory_entries SET importance = 5")
    monkeypatch.setattr(world.memory, "retrieve", lambda *_a, **_kw: [])
    assert (await world.brain.companion_turn("hi", world.chat, input_source="discord")).memories == {"always": [peanuts]}


async def test_a_roleplay_has_no_memories_behind_it(world: World) -> None:
    world.memory.add_fact(PEANUTS)
    scene = world.history.create_roleplay_chat("Scene", "a forest")
    assert (await world.brain.companion_turn("hi", scene, input_source="discord")).memories == {}
    assert "memories" not in world.history.load_entries(scene)[-1]
