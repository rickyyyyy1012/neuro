"""Roleplay characters with voices of their own. Offline."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from core.brain import CompanionBrain
from core.config import AppConfig, RoleplaySection
from core.features.cast import Character, cast_block, parse_cast, split_speaker, without_voices
from core.history import ChatHistory
from core.persona import roleplay_block

SCENARIO = "On a ship.\nCast: Ana | aaa111\ncast:  Old  Bob|bbb-222\nCast: Cy\nIt rains."
CAST = [Character("Ana", "aaa111"), Character("Old Bob", "bbb-222"), Character("Cy", "")]


def test_cast_lines() -> None:
    assert parse_cast(SCENARIO) == CAST
    assert parse_cast("On a ship. Cast: Ana | aaa111 Cast: Bob | bbb Cast: Cy") == [
        Character("Ana", "aaa111"), Character("Bob", "bbb"), Character("Cy", "")]
    assert parse_cast("Cast: Ana | \nCast: ana | second") == [Character("Ana", "")]  # the first one wins


@pytest.mark.parametrize("scenario", [
    "", "On a ship.", "Broadcast: news | abc", "Cast: | abc", f"Cast: {'x' * 60} | abc",
    "The cast: a bunch of people who do not trust each other at all, in one long sentence.",
])
def test_no_cast(scenario: str) -> None:
    assert parse_cast(scenario) == []


def test_at_most_eight() -> None:
    assert len(parse_cast("\n".join(f"Cast: N{i} | v{i}" for i in range(20)))) == 8


@pytest.mark.parametrize("reply, name, text", [
    ("[as: Ana] Land ahead.", "Ana", "Land ahead."),
    (" [AS: old bob]: Aye.", "Old Bob", "Aye."),
    ("[as: Nobody] Hm.", None, "Hm."),
    ("The wind drops.", None, "The wind drops."),
    ("[as: Ana] Land! [as: Cy] Where?", "Ana", "Land! Where?"),
    ("[sigh] Fine.", None, "[sigh] Fine."),
    ("[as: Ana]", "Ana", ""),
])
def test_the_prefix(reply: str, name: str | None, text: str) -> None:
    character, rest = split_speaker(reply, CAST)
    assert (character.name if character else None, rest) == (name, text)


def test_the_prompt() -> None:
    block = roleplay_block(SCENARIO, CAST)
    assert "aaa111" not in block and "bbb-222" not in block and "It rains." in block and "Cast: Ana\n" in block
    assert block.endswith(cast_block(CAST)) and "Ana, Old Bob, Cy" in block
    assert without_voices("No cast here | x") == "No cast here | x"


class Model:
    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[str, Any]] = []

    async def generate_json(self, system: str, contents: Any, _schema: Any, image: Any = None, **_kw: Any) -> Any:
        self.calls.append((system, contents))
        return {"reply": self.replies.pop(0), "tone": "angry"}


def _brain(tmp_path: Path, model: Model, scenario: str = SCENARIO, **roleplay: Any) -> tuple[CompanionBrain, str]:
    history = ChatHistory(tmp_path / "history")
    config = AppConfig(roleplay=RoleplaySection(**roleplay))
    brain = CompanionBrain(config, model, history, mood_path=tmp_path / "mood.json", schema=object())
    return brain, history.create_roleplay_chat("Ship", scenario)


async def test_a_turn_in_character(tmp_path: Path) -> None:
    model = Model("[as: Ana] Land ahead.", "The wind drops.", "[as: Cy] Hm.", "[as: Ana]")
    brain, chat_id = _brain(tmp_path, model)
    first = await brain.companion_turn("What do you see?", chat_id=chat_id)
    assert (first.reply, first.voice_id) == ("Land ahead.", "aaa111")
    narrator = await brain.companion_turn("And now?", chat_id=chat_id)
    assert (narrator.reply, narrator.voice_id) == ("The wind drops.", None)
    assert (await brain.companion_turn("Cy?", chat_id=chat_id)).voice_id is None  # no voice of their own
    assert (await brain.companion_turn("Ana?", chat_id=chat_id)).reply == "..."

    stored = brain.history.load_messages(chat_id)
    assert stored[1] == {"role": "assistant", "content": "Land ahead."}
    assert [e.get("as") for e in brain.history.load_entries(chat_id)][:6] == [None, "Ana", None, None, None, "Cy"]
    texts = [c["parts"][0]["text"] for c in model.calls[1][1]]
    assert "[as: Ana] Land ahead." in texts  # the model still knows who said it


async def test_switched_off_or_not_a_roleplay(tmp_path: Path) -> None:
    model = Model("[as: Ana] Land.", "[as: Ana] Land.")
    brain, chat_id = _brain(tmp_path, model, cast_enabled=False)
    result = await brain.companion_turn("hi", chat_id=chat_id)
    assert result.voice_id is None and "You play them all" not in model.calls[0][0]
    normal = brain.history.create_chat("Companion")
    assert (await brain.companion_turn("hi", chat_id=normal)).voice_id is None
