"""Many long messages: Neuro answers all the same, with less of the oldest ones in her prompt."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from core.brain import CompanionBrain, fit_messages
from core.config import AppConfig
from core.history import ChatHistory
from core.tools import ToolBox
from providers.gemini import GeminiProvider

NOW = datetime(2026, 12, 25, 21, 0, tzinfo=timezone.utc)
ANSWER = '{"reply": "Read it.", "mood_delta": {"energy": 0, "mischief": 0}, "new_memory": null, "react": null}'


def _client(sent: list[Any]) -> MagicMock:
    def generate(*, model: str, contents: list[dict[str, Any]], config: Any) -> Any:
        sent.append(contents)
        return SimpleNamespace(text=ANSWER, parsed=None, function_calls=None)

    client = MagicMock()
    client.models.generate_content.side_effect = generate
    return client


def _brain(tmp_path: Path, sent: list[Any], tools: Any = None) -> CompanionBrain:
    config = AppConfig()
    provider = GeminiProvider(config, client=_client(sent), log_path=tmp_path / "requests.jsonl")
    history = ChatHistory(tmp_path / "history", clock=lambda: NOW)
    return CompanionBrain(config, provider, history, mood_path=tmp_path / "mood.json", clock=lambda: NOW, tools=tools)


def _texts(contents: list[dict[str, Any]]) -> list[str]:
    return [part["text"] for item in contents for part in item["parts"]]


@pytest.mark.parametrize("with_tools", [False, True])
async def test_a_chat_full_of_pasted_files_is_still_answered(tmp_path: Path, with_tools: bool) -> None:
    sent: list[Any] = []
    tools = ToolBox(SimpleNamespace(config=AppConfig(), memory_dir=tmp_path, logs_dir=tmp_path, clock=lambda: NOW)) if with_tools else None
    brain = _brain(tmp_path, sent, tools)
    chat = brain.companion_chat_id()
    for n in range(15):
        brain.history.append(chat, "user", f"file {n} " + "x" * 7990)
        brain.history.append(chat, "assistant", f"answer {n} " + "y" * 780)
    assert (await brain.companion_turn("what do you think?", chat)).reply == "Read it."
    texts = _texts(sent[0])
    assert texts[-1] == "what do you think?"
    assert next(t for t in texts if t.startswith("file 14")) == "file 14 " + "x" * 7990  # the newest one is whole
    assert len(next(t for t in texts if t.startswith("file 5"))) < 1000
    assert len(brain.history.load_messages(chat)[0]["content"]) == 7997  # only the prompt has less


async def test_a_message_that_is_too_long_is_answered_and_does_not_block_the_next(tmp_path: Path) -> None:
    sent: list[Any] = []
    brain = _brain(tmp_path, sent)
    chat = brain.companion_chat_id()
    long = "the start " + "z" * 100_000 + " what is this?"
    await brain.companion_turn(long, chat)
    asked = _texts(sent[0])[-1]
    assert asked.startswith("the start ") and asked.endswith(" what is this?") and "left out" in asked
    await brain.companion_turn("so?", chat)
    assert _texts(sent[1])[-1] == "so?"
    assert brain.history.load_messages(chat)[0]["content"] == long


def test_the_oldest_are_shortened_first_and_then_left_out() -> None:
    messages = [{"role": "user", "content": str(n) * 3000, "ts": (NOW + timedelta(minutes=n)).isoformat()} for n in range(4)]
    assert fit_messages(messages, 100_000) == messages
    some = fit_messages(messages, 10_200)
    assert [len(m["content"]) == 3000 for m in some] == [False, True, True, True]
    few = fit_messages(messages, 2000)
    assert [m["content"][0] for m in few] == ["2", "3"] and all(len(m["content"]) < 1000 for m in few)
    assert fit_messages(messages, -5) == []
    assert all(len(m["content"]) == 3000 for m in messages)  # they are the history's own
