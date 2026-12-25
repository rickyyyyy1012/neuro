"""What the owner thinks of how Neuro talks: a correction said in the chat. Offline."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from core.brain import CompanionBrain
from core.config import AppConfig
from core.history import ChatHistory
from core.learned import MAX_LESSONS, Learned, read_correction, read_lesson

GUEST = {"id": "42", "name": "Alice", "is_owner": False}


class Model:
    def __init__(self) -> None:
        self.reply, self.correction = "Fine.", None  # type: tuple[str, Any]

    async def generate_json(self, *_a: Any, **_kw: Any) -> Any:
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
        class Memory:
            enabled = True
            learned = Learned(folder)
            read_summary = staticmethod(lambda: "")
            retrieve = staticmethod(lambda *_a, **_kw: [])
            forgotten_episode_points = staticmethod(set)

        self.now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
        self.model, self.learned, self.config = Model(), Memory.learned, AppConfig()
        self.brain = CompanionBrain(self.config, self.model, ChatHistory(folder / "history", clock=lambda: self.now), Memory(),  # type: ignore[arg-type]
                                    mood_path=folder / "mood.json", schema=object(), clock=lambda: self.now)

    async def say(self, text: str, reply: str = "Fine.", **more: Any) -> None:
        self.now += timedelta(minutes=1)
        self.model.reply = reply
        await self.brain.companion_turn(text, **{"input_source": "discord", **more})


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


# ------------------------------------------------------------- corrections


def _correction(words: Any, lesson: Any = "Do not call them champ.") -> dict[str, Any]:
    return {"their_words": words, "lesson": lesson}


async def test_a_correction_is_a_lesson_at_once(world: World) -> None:
    world.model.correction = _correction("Dont call me champ")
    await world.say("ugh. don't call me champ, ok?")
    assert world.learned.lessons() == ["Do not call them champ."]
    world.model.correction = _correction("call me champ", "Do call them champ.")
    await world.say("fine, call me champ")
    assert world.learned.lessons() == ["Do call them champ."]  # not both


async def test_who_and_what_cannot_correct_her(world: World) -> None:
    world.model.correction = _correction("dont call me champ")
    text = "dont call me champ"
    await world.say(text, speaker=GUEST)
    await world.say(text, chat_id=world.brain.history.create_roleplay_chat("Space", "On a ship."))
    await world.say(text, input_source="watch")
    await world.say(text, image=(b"png", "image/png"))  # it can show a web page
    await world.say("what did she say?", reply_to={"author_name": "Alice", "is_from_bot": False, "content": text})
    await world.brain.proactive_turn(text)
    world.brain.tools = WebTools()  # type: ignore[assignment]
    await world.say(text)
    world.brain.tools = None
    world.config.reflection.enabled = False
    await world.say(text)
    assert world.learned.lessons() == []


@pytest.mark.parametrize("raw", [
    None, "Do not", [], {}, _correction(None), _correction("..."), _correction("call me champion"), _correction("dont call me champ", None),
    _correction("dont call me champ", "The user dislikes champ."), _correction("dont call me champ", "Do " + "x" * 200),
])
def test_a_correction_without_evidence_is_none(raw: Any) -> None:
    assert read_correction(raw, "Don\u2019t call me champ") == ""


def test_a_lesson_takes_the_place_of_its_opposite(tmp_path: Path) -> None:
    learned = Learned(tmp_path)
    learned.change_lessons([f"Do {n}." for n in range(MAX_LESSONS)], [])
    learned.change_lessons(["Don't 3.", "Do 0"], ["Do 5."])
    assert learned.lessons() == [f"Do {n}." for n in (1, 2, 4, *range(6, MAX_LESSONS))] + ["Don't 3.", "Do 0"]
    assert read_lesson("  Do   not\nshout. ") == "Do not shout." and read_lesson("Doing it") == ""
