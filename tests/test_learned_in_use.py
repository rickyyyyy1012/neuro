"""What Neuro has learned, in files that something else has open for a moment: on Windows they cannot be read then.

Such a file is not an empty one. Nothing is written over it, no model call is spent on half of what there is, and it is done later.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any

import pytest

from core import files
from core.brain import CompanionBrain
from core.config import AppConfig
from core.features import consolidation, episodes, guest_summary, reflection
from core.features._registry import FeatureContext
from core.features.brain_ui import apply_action
from core.history import ChatHistory
from core.learned import OWNER, Learned
from core.memory import MemoryStore
from providers.gemini import TextAnswer

NIGHT = datetime(2026, 12, 23, 3, 5, tzinfo=timezone(timedelta(hours=2)))
MINUTE, HOUR, DAY = timedelta(minutes=1), timedelta(hours=1), timedelta(days=1)


class FakeModel:
    def __init__(self) -> None:
        self.answer: Any = {}
        self.during: Callable[[], Any] = lambda: None  # what happens while the model is thinking
        self.texts: list[str] = []

    async def generate_json(self, _system: str, contents: Any, _schema: Any, **_kw: Any) -> Any:
        self.texts.append(contents[-1]["parts"][0]["text"])
        self.during()
        return self.answer

    async def generate_text(self, _system: str, contents: Any, **_kw: Any) -> TextAnswer:
        return TextAnswer(await self.generate_json(_system, contents, None))


class World:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.config = AppConfig()
        self.config.memory.summaries.guest_summary_every_turns = 3
        self.memory = MemoryStore(self.config, embedder=lambda _text: [1.0, 0.0], embedding_dim=2, base_dir=tmp_path)
        self.learned, self.dir, self.model = self.memory.learned, self.memory.memory_dir, FakeModel()
        self.in_use: set[str] = set()  # names of files
        real = Path.read_text

        def read_text(path: Path, *args: Any, **kwargs: Any) -> str:
            if path.name in self.in_use and path.exists():
                raise PermissionError(13, "in use")
            return real(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read_text)
        monkeypatch.setattr(files.time, "sleep", lambda _s: None)

    def feature(self, module: Any) -> Any:
        """As after a start of the service."""
        context = FeatureContext(self.config, self.model, None, self.memory, memory_dir=self.dir, logs_dir=self.memory.logs_dir)
        return module.setup(context) if module is guest_summary else module.setup(context, schema=object())

    def summary(self, text: str) -> None:
        (self.dir / "summary.md").write_text(text + "\n", encoding="utf-8")

    def talk(self, count: int, at: datetime = NIGHT - 5 * HOUR, text: str = "message") -> None:
        for number in range(count):
            when = (at + number * MINUTE).isoformat()
            self.learned.log_turn(OWNER, f"{text} {number}", "ok", when)
            self.learned.log_exchange("chat", f"{text} {number}", "ok", when)
            self.learned.log_for_reflection(f"{text} {number}", "ok", when)

    def contents(self) -> dict[str, bytes]:
        """Her files, without the states of the jobs."""
        states = ("consolidation.json", "reflection.json", "summary_state.json")
        return {str(p.relative_to(self.dir)): p.read_bytes() for p in self.dir.rglob("*")
                if p.suffix in (".md", ".json", ".jsonl") and p.name not in states}


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    made = World(tmp_path, monkeypatch)
    yield made
    made.memory.close()


async def tick(feature: Any, now: datetime) -> None:
    """As the service does it: what a tick raises is only logged."""
    try:
        await feature.tick(now)
    except OSError:
        pass


# --------------------------------------------------------------- the store


def test_nothing_is_changed_in_a_file_that_cannot_be_read(world: World) -> None:
    learned = world.learned
    learned.change_lessons(["Do use puns."], [])
    learned.write_curiosity({OWNER: ["How is Ana?", "Did the exam go well?"]})
    learned.next_question(OWNER)
    learned.answered(OWNER, "Fine.")
    learned.write_reflection("2026-12-23", "- one")
    world.summary("Sister Ana.")
    world.talk(3)
    before = world.contents()
    for name, change in {
        "lessons.md": lambda: learned.change_lessons(["Do not shout."], []),
        "curiosity.json": lambda: learned.answered(OWNER, "How is Ana?"),
        "curiosity_offers.json": lambda: (learned.next_question(OWNER), learned.answered(OWNER, "Fine.")),
        "2026-12-23.md": lambda: learned.write_reflection("2026-12-23", "- two"),
        "owner.jsonl": lambda: learned.write_summary(OWNER, "New.", 2),
        "pending.jsonl": lambda: learned.reflected(2),
        "episodes_waiting.jsonl": lambda: learned.drop_waiting({0, 1}),
    }.items():
        world.in_use = {name}
        with pytest.raises(OSError):
            change()
        assert world.contents() == before, name
    for name in ("curiosity.json", "curiosity_offers.json"):
        world.in_use = {name}
        with pytest.raises(OSError):
            learned.expire_questions(NIGHT.date() + 90 * DAY)
        assert world.contents() == before, name


def test_a_prompt_goes_on_without_it(world: World) -> None:
    learned = world.learned
    learned.write_notes(["Keep it short."])
    learned.write_relationship(OWNER, "Old friends.")
    learned.change_lessons(["Do use puns."], [])
    learned.write_curiosity({OWNER: ["How is Ana?"]})
    world.summary("Sister Ana.")
    world.in_use = {path.name for path in world.dir.rglob("*") if path.is_file()}
    assert (learned.notes(), learned.relationship(OWNER), learned.lessons(), learned.curiosity(), learned.next_question(OWNER),
            learned.summary(OWNER)) == ("", "", [], {}, "", "")


def test_episodes_that_cannot_be_read_now_are_not_forgotten(world: World) -> None:
    world.learned.add_episode({"chat_id": "a", "points": ["one"]})
    assert len(world.learned.episodes()) == 1
    world.learned.add_episode({"chat_id": "b", "points": ["two"]})
    world.in_use = {"episodes.jsonl"}
    assert len(world.learned.episodes()) == 1  # those of the last time
    world.in_use = set()
    assert len(world.learned.episodes()) == 2


async def test_a_turn_keeps_its_reply_and_the_older_lessons(world: World, tmp_path: Path) -> None:
    world.learned.change_lessons(["Do use puns."], [])
    model = FakeModel()
    model.answer = {"reply": "Fine.", "mood_delta": {}, "new_memory": None, "react": None,
                    "correction": {"their_words": "do not shout", "lesson": "Do not shout."}}
    brain = CompanionBrain(world.config, model, ChatHistory(tmp_path / "history"), world.memory, mood_path=tmp_path / "mood.json",
                           schema=object(), clock=lambda: NIGHT)
    world.in_use = {"lessons.md"}
    assert (await brain.companion_turn("please do not shout")).reply == "Fine."
    world.in_use = set()
    assert world.learned.corrections() == ["Do use puns."] and len(world.learned.waiting_reflection()) == 1
    await brain.companion_turn("i said do not shout")
    assert world.learned.corrections() == ["Do use puns.", "Do not shout."]


# ---------------------------------------------------------------- the jobs


@pytest.mark.parametrize("name", ["summary.md", "owner.jsonl"])
async def test_the_summary_of_months_is_not_replaced(world: World, name: str) -> None:
    world.summary("Sister Ana. Allergic to nuts.")
    world.talk(3)
    world.model.answer = "They said message."
    before, feature = world.contents(), world.feature(guest_summary)
    world.in_use = {name}
    await tick(feature, NIGHT)
    assert world.contents() == before and world.model.texts == []
    world.in_use = set()
    await tick(feature, NIGHT + HOUR)
    assert "Sister Ana." in world.model.texts[0] and world.learned.summary(OWNER) == "They said message."


async def test_the_exchanges_in_use_after_the_call_are_not_summarised_twice(world: World) -> None:
    """Else each try would put them into the summary once more."""
    world.summary("Sister Ana.")
    world.talk(3)
    world.model.answer, before = "New.", world.contents()
    world.model.during = lambda: world.in_use.add("owner.jsonl")
    await tick(world.feature(guest_summary), NIGHT)
    assert world.contents() == before


@pytest.mark.parametrize("name", ["notes_to_self.md", "curiosity.json", "owner.md"])
async def test_a_nightly_pass_waits_for_her_notes(world: World, name: str) -> None:
    """The model writes them anew from what it is shown, so it must not be shown "(none)"."""
    world.learned.write_notes(["Keep it short.", "Ask one thing."])
    world.learned.write_relationship(OWNER, "Old friends.")
    world.learned.write_curiosity({OWNER: ["How is Ana?"]})
    world.memory.add_fact("Likes tea")
    world.model.answer = {"notes_to_self": ["New."], "relationship_notes": [{"speaker_id": OWNER, "note": "New."}],
                          "curiosity": [{"speaker_id": OWNER, "question": "Which tea?"}]}
    world.config.consolidation.sort_new_facts = False
    before, feature = world.contents(), world.feature(consolidation)
    world.in_use = {name}
    for minute in range(3):
        await tick(feature, NIGHT + minute * MINUTE)
    assert world.contents() == before and world.model.texts == []
    world.in_use = set()
    await tick(feature, NIGHT + 3 * MINUTE)
    assert len(world.model.texts) == 1 and world.learned.notes() == "- New."
    assert world.learned.curiosity() == {OWNER: ["How is Ana?", "Which tea?"]}


@pytest.mark.parametrize("name", ["curiosity.json", "curiosity_offers.json"])
async def test_what_a_pass_could_not_write_is_written_later_without_a_request(world: World, name: str) -> None:
    world.learned.write_curiosity({OWNER: ["How is Ana?", "Did the exam go well?"]})
    world.learned.expire_questions(NIGHT.date())
    world.memory.add_fact("Likes tea")
    world.model.answer = {"curiosity": [{"speaker_id": OWNER, "question": "Which tea?"}], "notes_to_self": ["New."]}
    feature = world.feature(consolidation)
    world.model.during = lambda: world.in_use.add(name)
    await tick(feature, NIGHT)
    await tick(feature, NIGHT + MINUTE)
    world.in_use = set()
    assert set(world.learned.curiosity()[OWNER]) >= {"How is Ana?", "Did the exam go well?"}
    await tick(feature, NIGHT + 2 * MINUTE)
    assert world.learned.curiosity() == {OWNER: ["How is Ana?", "Did the exam go well?", "Which tea?"]}
    assert world.learned.notes() == "- New." and len(world.model.texts) == 1


async def test_a_forgetting_is_not_passed_over(world: World) -> None:
    fact = world.memory.add_fact("The user smokes a lot.")
    world.learned.write_notes(["The user smokes a lot."])
    world.learned.write_relationship(OWNER, "Old friends.")
    apply_action(world.memory.connection, "forget", fact)
    feature = world.feature(consolidation)
    now = (datetime.now(timezone.utc).astimezone(NIGHT.tzinfo) + DAY).replace(hour=12)  # the first pass waits for the night
    world.in_use = {"notes_to_self.md"}
    await tick(feature, now)
    world.in_use = set()
    await tick(feature, now + MINUTE)
    assert len(world.model.texts) == 1 and world.learned.notes() == ""


@pytest.mark.parametrize("name", ["lessons.md", "pending.jsonl"])
async def test_a_reflection_waits_for_its_files(world: World, name: str) -> None:
    world.learned.change_lessons(["Do use puns."], [])
    world.talk(12)
    world.model.answer = {"lessons": [{"lesson": "Do ask about the exam.", "exchanges": [1]}]}
    before, feature = world.contents(), world.feature(reflection)
    world.in_use = {name}
    await tick(feature, NIGHT)
    assert world.contents() == before and world.model.texts == []
    world.in_use = set()
    await tick(feature, NIGHT + HOUR)
    assert "Do use puns." in world.model.texts[0] and world.learned.lessons() == ["Do use puns.", "Do ask about the exam."]


async def test_the_exchanges_are_read_a_second_time_for_the_prompt(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """In use just then, they are not none: the night is not over."""
    world.talk(12)
    feature = world.feature(reflection)
    real = Learned.waiting_reflection

    def once(learned: Learned) -> Any:
        found = real(learned)
        world.in_use = {"pending.jsonl"}
        return found

    with monkeypatch.context() as patch:
        patch.setattr(Learned, "waiting_reflection", once)
        await tick(feature, NIGHT)
    world.in_use = set()
    assert world.model.texts == [] and len(world.learned.waiting_reflection()) == 12
    await tick(feature, NIGHT + HOUR)
    assert len(world.model.texts) == 1 and world.learned.waiting_reflection() == []


async def test_what_was_said_during_an_episode_stays(world: World) -> None:
    world.learned.episodes_path.touch()
    world.talk(5)
    world.model.answer = {"points": [{"exchanges": [1], "kind": "topic", "text": "The user talked."}]}
    feature = world.feature(episodes)

    def during() -> None:
        world.talk(3, NIGHT, "meanwhile")
        world.in_use.add("episodes_waiting.jsonl")

    world.model.during = during
    await tick(feature, NIGHT)
    world.in_use = set()
    assert len(world.learned.waiting_exchanges()) == 8 and len(world.learned.episodes()) == 1
    for minute in range(10, 20):
        await tick(feature, NIGHT + minute * MINUTE)
    assert [item["user"] for item in world.learned.waiting_exchanges()] == ["meanwhile 0", "meanwhile 1", "meanwhile 2"]
    assert len(world.model.texts) == 1 and len(world.learned.episodes()) == 1


@pytest.mark.parametrize("name", ["episodes.jsonl", "episodes_waiting.jsonl"])
async def test_no_conversation_is_noted_twice(world: World, name: str) -> None:
    world.learned.episodes_path.touch()
    world.talk(5)
    world.model.answer = {"points": []}
    waiting = (world.dir / "episodes_waiting.jsonl").read_bytes()
    await tick(world.feature(episodes), NIGHT)
    (world.dir / "episodes_waiting.jsonl").write_bytes(waiting)  # the service stopped before they were dropped
    world.memory.learned = Learned(world.dir)
    feature = world.feature(episodes)
    world.in_use = {name}
    await tick(feature, NIGHT + HOUR)
    assert (world.dir / "episodes_waiting.jsonl").read_bytes() == waiting
    world.in_use = set()
    await tick(feature, NIGHT + 2 * HOUR)
    assert len(world.model.texts) == 1 and world.memory.learned.waiting_exchanges() == []


# --------------------------------------------------- the states of the jobs


@pytest.mark.parametrize("module, name", [(reflection, "reflection.json"), (consolidation, "consolidation.json")])
async def test_a_state_in_use_at_the_start_does_not_make_the_night_begin_again(world: World, module: Any, name: str) -> None:
    world.config.consolidation.sort_new_facts = False
    world.talk(12)
    world.memory.add_fact("Likes tea")
    await tick(world.feature(module), NIGHT)
    state = (world.dir / name).read_bytes()
    assert len(world.model.texts) == 1 and json.loads(state)["last_run"] == NIGHT.isoformat()
    world.talk(12, NIGHT - 20 * MINUTE)
    world.memory.add_fact("Likes coffee")
    world.in_use = {name}
    feature = world.feature(module)
    await tick(feature, NIGHT + 3 * HOUR)
    world.in_use = set()
    await tick(feature, NIGHT + 3 * HOUR + MINUTE)
    assert len(world.model.texts) == 1 and (world.dir / name).read_bytes() == state
    await tick(feature, NIGHT + DAY)
    assert len(world.model.texts) == 2
