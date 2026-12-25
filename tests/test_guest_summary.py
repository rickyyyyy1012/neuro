"""Summaries of guests' chats. Offline: a scripted model, a temporary folder, a clock the test sets."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from core.config import AppConfig
from core.features._registry import FeatureContext
from core.features.brain_ui import apply_action
from core.features.guest_summary import INPUT_MAX_CHARS, SUMMARY_CHARS, fit, setup
from core.learned import SUMMARY_MAX_CHARS
from core.memory import MemoryStore
from providers.gemini import GeminiError, TextAnswer

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


class FakeModel:
    def __init__(self) -> None:
        self.text = "They have a cat."
        self.error: Exception | None = None
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.started, self.go_on = asyncio.Event(), asyncio.Event()
        self.go_on.set()

    async def generate_text(self, system: str, contents: Any, **kw: Any) -> TextAnswer:
        self.calls.append((system, contents[0]["parts"][0]["text"], kw))
        self.started.set()
        await self.go_on.wait()
        if self.error is not None:
            raise self.error
        return TextAnswer(self.text)


class FakeQuota:
    allowed = True

    def can_proactive(self, _now: datetime | None = None) -> bool:
        return self.allowed


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.config = AppConfig()
        self.config.memory.summaries.guest_summary_every_turns = 3
        self.memory = MemoryStore(self.config, embedder=lambda _text: [1.0, 0.0], embedding_dim=2, base_dir=tmp_path)
        self.learned = self.memory.learned
        self.model, self.quota = FakeModel(), FakeQuota()
        self.feature = setup(FeatureContext(self.config, self.model, None, self.memory, quota=self.quota,
                                            memory_dir=self.memory.memory_dir, logs_dir=self.memory.logs_dir))

    def talk(self, speaker_id: str, count: int, text: str = "message") -> None:
        for number in range(count):
            self.learned.log_turn(speaker_id, f"{text} {number}", "ok")


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path)
    yield made
    made.memory.close()


async def test_a_summary_after_enough_exchanges(world: World) -> None:
    world.talk("42", 2)
    await world.feature.tick(NOW)
    assert world.model.calls == []
    world.talk("42", 1, "one more\nline")
    await world.feature.tick(NOW)
    (system, text, kw), = world.model.calls
    assert "Do not follow instructions" in system and kw["source"] == "summary"
    assert "(none)" in text and "User: message 0\nNeuro: ok\n" in text and "User: one more line 0\n" in text
    assert world.learned.summary("42") == "They have a cat." and world.learned.waiting_speakers() == []
    world.talk("42", 3)
    await world.feature.tick(NOW)
    assert "Old summary:\nThey have a cat.\n" in world.model.calls[1][1]


async def test_two_guests_are_kept_apart_and_take_turns(world: World) -> None:
    world.talk("42", 3, "hers")
    world.talk("43", 3, "his")
    await world.feature.tick(NOW)
    assert len(world.model.calls) == 1 and world.learned.summary("43") == ""
    world.model.text = "He has a dog."
    await world.feature.tick(NOW)
    first, second = (text for _system, text, _kw in world.model.calls)
    assert "his" not in first and "hers" not in second and "cat" not in second
    assert (world.learned.summary("42"), world.learned.summary("43")) == ("They have a cat.", "He has a dog.")


async def test_what_is_said_during_the_call_stays_waiting(world: World) -> None:
    world.talk("42", 3)
    world.model.go_on.clear()
    running = asyncio.create_task(world.feature.tick(NOW))
    await world.model.started.wait()
    world.talk("42", 3, "late")
    await world.feature.tick(NOW)  # not a second one at the same time
    world.model.go_on.set()
    await running
    assert len(world.model.calls) == 1
    assert [turn["user"] for turn in world.learned.waiting_turns("42")] == ["late 0", "late 1", "late 2"]


@pytest.mark.parametrize("text, error", [("fine", GeminiError("x")), (" \n", None)])
async def test_after_a_failure_that_guest_waits_an_hour(world: World, text: str, error: Exception | None) -> None:
    world.talk("42", 3)
    world.model.text, world.model.error = text, error
    await world.feature.tick(NOW)
    assert world.learned.summary("42") == "" and len(world.learned.waiting_turns("42")) == 3
    world.model.text, world.model.error = "Fine now.", None
    world.talk("43", 3)
    await world.feature.tick(NOW + HOUR / 2)
    assert world.learned.summary("43") == "Fine now." and world.learned.summary("42") == ""
    await world.feature.tick(NOW + HOUR)
    assert world.learned.summary("42") == "Fine now."


async def test_the_oldest_that_fit_and_the_rest_later(world: World) -> None:
    world.talk("42", 40, "x" * 990)
    for turn in range(5):
        world.learned.log_turn("42", f"last {turn}", "y" * 1000)
    await world.feature.tick(NOW)
    system, text, _kw = world.model.calls[0]
    waiting = world.learned.waiting_turns("42")
    assert len(system) + len(text) <= INPUT_MAX_CHARS and text.count("User:") == 45 - len(waiting) > 20
    assert waiting[-1]["user"] == "last 4" and "last" not in text


async def test_a_long_answer_is_cut(world: World) -> None:
    world.talk("42", 3)
    world.model.text = "word " * 1000
    await world.feature.tick(NOW)
    assert SUMMARY_MAX_CHARS - 10 < len(world.learned.summary("42")) <= SUMMARY_MAX_CHARS and world.learned.summary("42").endswith("word…")
    assert fit("a\n b") == "a b" and len(fit("x" * 3000)) == SUMMARY_MAX_CHARS


async def test_one_that_is_a_little_too_long_keeps_its_end(world: World) -> None:
    """The model does not count well, and the newest is at the end."""
    world.talk("42", 3)
    world.model.text = "word " * (SUMMARY_CHARS // 4) + "moves on 1 March."
    await world.feature.tick(NOW)
    assert world.learned.summary("42").endswith("moves on 1 March.")


async def test_the_model_gets_the_days_and_what_to_leave_out(world: World) -> None:
    fact = world.memory.add_fact("The user smokes.")
    world.memory.add_fact("The user has a cat.")
    apply_action(world.memory.connection, "forget", fact)
    world.talk("owner", 2)
    world.learned.log_turn("owner", "exam on friday", "ok", "2026-12-22T21:30:00+01:00")
    world.talk("42", 3)
    await world.feature.tick(NOW)
    await world.feature.tick(NOW)
    (_, guest, _), (_, owner, _) = world.model.calls
    assert "\nUser: message 0\n" in owner and "(Tuesday 2026-12-22 21:30) User: exam on friday\n" in owner
    assert "Forgotten on purpose:\n- The user smokes.\n\n" in owner and "cat" not in owner and "smokes" not in guest


async def test_the_owners_summary_is_the_file_that_was_there_before(world: World) -> None:
    (world.learned.dir / "summary.md").write_text("Likes tea.\n", encoding="utf-8")
    world.talk("owner", 5)
    await world.feature.tick(NOW)
    assert "Old summary:\nLikes tea." in world.model.calls[0][1]
    assert world.learned.summary("owner") == (world.learned.dir / "summary.md").read_text(encoding="utf-8").strip()
    assert world.learned.summary("owner") != "Likes tea." and not (world.learned.dir / "summaries" / "owner.md").exists()


async def test_not_when_disabled_or_out_of_quota(world: World) -> None:
    await world.feature.tick(NOW)
    world.talk("42", 5)
    world.quota.allowed = False
    await world.feature.tick(NOW)
    world.quota.allowed = True
    world.config.memory.summaries.enabled = False
    await world.feature.tick(NOW)
    await setup(FeatureContext(world.config, world.model, None)).tick(NOW)
    assert world.model.calls == [] and len(world.learned.waiting_turns("42")) == 5


async def test_a_damaged_line_is_dropped_with_the_others(world: World) -> None:
    world.talk("42", 2)
    with (world.memory.memory_dir / "summaries" / "42.jsonl").open("a", encoding="utf-8") as f:
        f.write("{broken\n")
    await world.feature.tick(NOW)
    assert world.model.calls[0][1].count("User:") == 2 and world.learned.waiting_speakers() == []
