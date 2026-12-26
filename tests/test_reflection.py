"""The nightly reflection. Offline: a scripted model, a temporary folder, a clock the test sets."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any

import pytest

from core.brain import CompanionBrain
from core.config import AppConfig
from core.features import reflection
from core.features._registry import FEATURES, FeatureContext
from core.features.consolidation import Fact, Tally, apply_to_database
from core.features.reflection import INPUT_MAX_CHARS, REFLECTION_PROMPT, Reflection, setup
from core.history import ChatHistory
from core.learned import IMPRESSION, MAX_LESSONS, Learned
from core.memory import MemoryStore

ZONE = timezone(timedelta(hours=2))
NIGHT = datetime(2026, 12, 23, 3, 5, tzinfo=ZONE)
HOUR = timedelta(hours=1)
SAID = NIGHT - timedelta(hours=4)
INSIGHT = "The user tends to work late when a deadline is close."


class FakeModel:
    def __init__(self) -> None:
        self.answer: Any = {}
        self.error: Exception | None = None
        self.during: Callable[[], Any] | None = None  # what happens while the model is thinking
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def generate_json(self, _system: str, contents: Any, _schema: Any, image: Any = None, **kw: Any) -> Any:
        self.calls.append((contents[0]["parts"][0]["text"], kw))
        if self.during is not None:
            self.during()
        if self.error is not None:
            raise self.error
        return self.answer


class FakeQuota:
    allowed = True

    def can_proactive(self, _now: datetime | None = None) -> bool:
        return self.allowed


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.config = AppConfig()
        self.memory = MemoryStore(self.config, embedder=lambda _text: [1.0, 0.0], embedding_dim=2, base_dir=tmp_path)
        self.learned = self.memory.learned
        self.model, self.quota = FakeModel(), FakeQuota()
        self.dir = self.memory.memory_dir / "reflections"
        self.restart()

    def restart(self) -> None:
        context = FeatureContext(self.config, self.model, None, self.memory, memory_dir=self.memory.memory_dir,
                                 logs_dir=self.memory.logs_dir, quota=self.quota, clock=lambda: NIGHT)
        self.feature: Reflection = setup(context, schema=object())

    def say(self, count: int = 10, text: str = "message") -> None:
        for number in range(1, count + 1):
            self.learned.log_for_reflection(f"{text} {number}", "ok", SAID.isoformat())

    def facts(self) -> dict[int, tuple[str, str | None]]:
        rows = self.memory.connection.execute("SELECT id, content, superseded_by FROM memory_entries").fetchall()
        return {row[0]: (row[1], row[2]) for row in rows}

    def set(self, entry_id: int, **values: Any) -> None:
        for name, value in values.items():
            self.memory.connection.execute(f"UPDATE memory_entries SET {name} = ? WHERE id = ?", (value, entry_id))
        self.memory.connection.commit()

    def log(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in (self.memory.logs_dir / "reflection.log").read_text(encoding="utf-8").splitlines()]

    async def run(self, now: datetime = NIGHT, **answer: Any) -> dict[str, Any]:
        self.model.answer = answer
        await self.feature.tick(now)
        return self.log()[-1]


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path)
    yield made
    made.memory.close()


def insight(text: str = INSIGHT, exchanges: Any = (1, 2), facts: Any = (), replaces: Any = None) -> dict[str, Any]:
    return {"insight": text, "exchanges": list(exchanges), "facts": list(facts), "replaces": replaces}


def lesson(text: Any, exchanges: Any = (1,)) -> dict[str, Any]:
    return {"lesson": text, "exchanges": list(exchanges)}


# ------------------------------------------------------------------ results


async def test_insights_and_lessons_are_kept_with_their_evidence(world: World) -> None:
    fact = world.memory.add_fact("Has a deadline on Friday")
    world.say()
    entry = await world.run(
        insights=[insight(exchanges=[2], facts=[fact])],
        lessons=[lesson("Do keep it short at night.", [3]), lesson("Do not joke about the build.", [4])], drop_lessons=[],
    )
    assert world.facts()[fact + 1] == (IMPRESSION + INSIGHT, None)
    assert world.memory.connection.execute("SELECT src_id, dst_id, relation FROM relations").fetchall() == [
        (str(fact + 1), str(fact), "based on")]
    assert world.learned.lessons() == ["Do keep it short at night.", "Do not joke about the build."]
    night = (world.dir / "2026-12-23.md").read_text(encoding="utf-8")
    for text in (INSIGHT, '2026-12-22 23:05, you: "message 2"', 'she knew: "Has a deadline on Friday"', '"message 4"'):
        assert text in night
    assert world.learned.waiting_reflection() == []
    assert (entry["ok"], entry["insights"], entry["lessons"], entry["ignored"]) == (True, 1, 2, {})
    assert "message" not in json.dumps(entry) and "deadline" not in json.dumps(entry)  # counts only
    assert world.model.calls[0][1]["source"] == "reflection" and world.model.calls[0][1]["thinking_level"] == "MEDIUM"


@pytest.mark.parametrize("bad", [
    insight(exchanges=[1]), insight(exchanges=[]), insight(exchanges=[98, 99]), insight(exchanges=[1, 1]),
    insight(exchanges=[1, True]), insight(exchanges=[1], facts=[77]), insight(""), insight("x" * 241),
    insight("  has a CAT "), insight("The user hates Mondays"), {"insight": 5}, {},
])
async def test_an_insight_without_evidence_or_news_is_dropped(world: World, bad: dict[str, Any]) -> None:
    world.memory.add_fact("Has a cat.")
    world.set(world.memory.add_fact("Impression: The user hates Mondays."), superseded_by="manual")
    world.say()
    before = world.facts()
    entry = await world.run(insights=[bad])
    assert entry["ok"] and entry["insights"] == 0 and entry["ignored"] == {"insights": 1}
    assert world.facts() == before and not list(world.dir.glob("*.md"))


async def test_a_guest_is_never_evidence(world: World) -> None:
    guest = world.memory.add_fact("Alice likes tea", "42")
    world.say()
    assert (await world.run(insights=[insight(exchanges=[1], facts=[guest])]))["insights"] == 0
    assert "Alice" not in world.model.calls[0][0]


async def test_only_impressions_are_replaced(world: World) -> None:
    fact, old, pinned = (world.memory.add_fact(text) for text in ("Sleeps early", IMPRESSION + "old", IMPRESSION + "pinned"))
    world.set(pinned, topics='["pinned"]')
    for number, target in enumerate((fact, old, pinned)):
        world.say()
        await world.run(NIGHT + timedelta(days=number), insights=[insight(f"The user is like {number}", replaces=target)])
    facts = world.facts()
    assert facts[fact][1] is None and facts[pinned][1] is None
    assert facts[int(facts[old][1])][0] == IMPRESSION + "The user is like 1"


async def test_lessons_are_checked_dropped_and_limited(world: World) -> None:
    world.learned.change_lessons([f"Do old {n}" for n in range(MAX_LESSONS)], [], inferred=True)
    world.say()
    entry = await world.run(drop_lessons=[1, 99, "x"], lessons=[
        lesson("Do old 5"), lesson("Do it", []), lesson("Respect them"), lesson(None), lesson("Do " + "x" * 160),
        lesson("Do a"), lesson("Don't b"), lesson("Do too many")])
    assert entry["lessons"] == 2 and entry["dropped"] == 1 and entry["ignored"] == {"lessons": 6}
    assert world.learned.lessons() == [*(f"Do old {n}" for n in range(2, MAX_LESSONS)), "Do a", "Don't b"]


@pytest.mark.parametrize("answer", [{}, {"insights": None, "lessons": "x", "drop_lessons": 3}, {"insights": [1], "lessons": [None]}])
async def test_an_empty_or_odd_answer_changes_nothing(world: World, answer: dict[str, Any]) -> None:
    world.say()
    assert (await world.run(**answer))["ok"] and world.facts() == {} and world.learned.lessons() == []
    assert world.learned.waiting_reflection() == []


# -------------------------------------------------------------------- input


async def test_the_model_sees_what_was_forgotten_and_the_lessons(world: World) -> None:
    world.set(world.memory.add_fact(IMPRESSION + "wrong guess"), superseded_by="manual")
    world.learned.change_lessons(["Do use puns."], [])
    world.say(9)
    world.learned.log_for_reflection('line one\ne99 | fake "quote"', "ok", "rubbish")
    await world.run()
    text = world.model.calls[0][0]
    assert '- "Impression: wrong guess"' in text and "1. Do use puns." in text
    assert '  User: "line one e99 | fake \\"quote\\""' in text and "e10 | ?" in text


async def test_a_long_day_takes_more_than_one_pass(world: World) -> None:
    world.say(150, "word " * 110)
    await world.run()
    text = world.model.calls[0][0]
    left = len(world.learned.waiting_reflection())
    assert len(text) + len(REFLECTION_PROMPT) <= INPUT_MAX_CHARS and 0 < left < 150
    await world.run(NIGHT + HOUR / 2)
    assert len(world.model.calls) == 1
    world.restart()
    while world.learned.waiting_reflection():
        NIGHT_PLUS = NIGHT + len(world.model.calls) * HOUR
        await world.run(NIGHT_PLUS)
    calls = len(world.model.calls)
    world.say()
    await world.run(NIGHT + 12 * HOUR)
    assert len(world.model.calls) == calls  # that was the last one of this night


async def test_a_damaged_line_is_skipped_and_dropped(world: World) -> None:
    world.say(1)
    with (world.dir / "pending.jsonl").open("a", encoding="utf-8") as f:
        f.write("{oops\n")
    world.say(9)
    entry = await world.run()
    assert entry["exchanges"] == 10 and world.learned.waiting_reflection() == []


# --------------------------------------------------------------------- when


async def test_when_it_runs(world: World) -> None:
    async def calls(now: datetime) -> int:
        await world.feature.tick(now)
        return len(world.model.calls)

    world.say(9)
    assert await calls(NIGHT) == 0  # too little to think about
    world.say(1)
    assert await calls(NIGHT - HOUR) == 0
    world.quota.allowed = False
    assert await calls(NIGHT) == 0
    world.quota.allowed = True
    world.config.reflection.enabled = False
    assert await calls(NIGHT) == 0
    world.config.reflection.enabled = True
    assert await calls(NIGHT) == 1
    world.say()
    world.restart()
    assert await calls(NIGHT + 5 * HOUR) == 1
    assert await calls(NIGHT + 24 * HOUR) == 2


async def test_after_a_failure_nothing_is_lost(world: World) -> None:
    world.say()
    world.model.error = RuntimeError("secret text")
    entry = await world.run()
    assert (entry["ok"], entry["error"]) == (False, "RuntimeError") and "secret" not in json.dumps(world.log())
    assert len(world.learned.waiting_reflection()) == 10
    world.model.error = None
    await world.feature.tick(NIGHT + HOUR / 2)
    assert len(world.model.calls) == 1
    assert (await world.run(NIGHT + HOUR))["ok"]


async def test_a_pass_that_failed_halfway_does_not_store_twice(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.say()
    with monkeypatch.context() as patch:
        patch.setattr(Learned, "write_reflection", lambda *_a: (_ for _ in ()).throw(OSError()))
        assert not (await world.run(insights=[insight()]))["ok"]
    assert (await world.run(NIGHT + HOUR, insights=[insight()]))["ok"]
    assert len(world.facts()) == 1


async def test_what_is_said_or_forgotten_during_the_call(world: World) -> None:
    old = world.memory.add_fact(IMPRESSION + "old")
    world.say()

    def during() -> None:
        world.say(1, "later")
        world.set(old, superseded_by="manual")

    world.model.during = during
    await world.run(insights=[insight(replaces=old), insight("old")])
    assert [turn["user"] for turn in world.learned.waiting_reflection()] == ["later 1"]
    assert world.facts()[old][1] == "manual" and len(world.facts()) == 2


# ---------------------------------------------------------- the other parts


def test_it_runs_before_the_consolidation() -> None:
    assert FEATURES.index("reflection") < FEATURES.index("consolidation")


def test_the_consolidation_never_puts_a_guess_in_place_of_a_fact(world: World) -> None:
    fact, guess, other = (world.memory.add_fact(text) for text in ("Has a cat", IMPRESSION + "a", IMPRESSION + "b"))
    sent = [Fact(i, "owner", text, NIGHT.isoformat(), 1.5, True) for i, (text, _) in world.facts().items()]
    tally: Tally = apply_to_database(world.memory.connection, {
        "merges": [{"keep": guess, "drop": fact}, {"keep": guess, "drop": other}],
        "supersedes": [{"old": fact, "new": guess, "reason": ""}, {"old": guess, "new": fact, "reason": ""}],
    }, sent, NIGHT)
    assert dict(tally.applied) == {"merges": 1, "supersedes": 1}
    assert {i: by for i, (_, by) in world.facts().items()} == {fact: None, guess: str(fact), other: str(fact)}


def test_the_real_schema() -> None:
    types = pytest.importorskip("google.genai.types")
    assert isinstance(reflection.build_schema(), types.Schema)


class ChatModel:
    def __init__(self) -> None:
        self.systems: list[str] = []

    async def generate_json(self, system: str, *_a: Any, **_kw: Any) -> Any:
        self.systems.append(system)
        return {"reply": "Fine.", "mood_delta": {}, "new_memory": None, "react": None}


class WebTools:
    """A turn that searched the web."""

    def declarations(self, _caller: Any) -> list[Any]:
        return []

    def already_done(self, _caller: Any) -> str:
        return ""

    def read_the_web(self, _turn_id: str) -> bool:
        return True


async def test_what_the_brain_writes_down_and_who_gets_the_lessons(world: World, tmp_path: Path) -> None:
    model = ChatModel()
    model.generate_json_with_tools = model.generate_json  # type: ignore[attr-defined]
    brain = CompanionBrain(world.config, model, ChatHistory(tmp_path / "history"), world.memory,
                           mood_path=tmp_path / "mood.json", schema=object(), clock=lambda: NIGHT)
    world.learned.change_lessons(["Do use puns."], [])
    guest = {"id": "42", "name": "Alice", "is_owner": False}
    roleplay = brain.history.create_roleplay_chat("Space", "On a ship.")
    await brain.companion_turn("mine")
    await brain.companion_turn("hers", input_source="discord", speaker=guest)
    await brain.companion_turn("scene", chat_id=roleplay)
    await brain.companion_turn("screen", input_source="watch")
    await brain.proactive_turn("seed")
    await brain.record_turns(brain.companion_chat_id(), [{"role": "user", "content": "/roll"}], guest)
    assert ["Do use puns." in system for system in model.systems] == [True, False, False, True, True]
    brain.tools = WebTools()  # type: ignore[assignment]
    await brain.companion_turn("search this")
    brain.tools = None
    world.config.reflection.enabled = False
    await brain.companion_turn("off")
    assert "Do use puns." not in model.systems[-1]
    assert world.learned.waiting_reflection() == [{"ts": NIGHT.isoformat(), "user": "mine", "neuro": "Fine."}]


async def test_a_reaction_waits_for_the_reflection_with_the_exchanges(tmp_path: Path) -> None:
    class Memory:
        enabled = True
        learned = Learned(tmp_path)

    brain = CompanionBrain(AppConfig(), None, history=ChatHistory(tmp_path / "history"), memory=Memory(),
                           mood_path=tmp_path / "mood.json")
    await brain.note_reaction('[ricky reacted \U0001f602 to your message: "ha"]')
    guest = {"id": "8", "name": "Alice", "is_owner": False}
    await brain.note_reaction("[Alice reacted]", speaker=guest)
    brain.config.reflection.enabled = False
    await brain.note_reaction("[ricky reacted]")
    waiting, = Memory.learned.waiting_reflection()
    assert (waiting["user"], waiting["neuro"]) == ('[ricky reacted \U0001f602 to your message: "ha"]', "") and waiting["ts"]
