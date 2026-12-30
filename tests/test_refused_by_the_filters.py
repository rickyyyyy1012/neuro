"""One thing that Gemini's filters refuse, among those that a job sends together: it must not stop the job for good.

Every step runs after a restart of the service, so all of it has to be in the state files.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any

import pytest

from core.config import AppConfig
from core.features import consolidation, guest_summary
from core.features._registry import FeatureContext
from core.features.brain_ui import apply_action
from core.features.reflection import MAX_BLOCKED
from core.learned import OWNER, SUMMARY_MAX_CHARS
from core.memory import MemoryStore
from providers.gemini import GeminiBlockedError, TextAnswer

NIGHT = datetime(2026, 12, 23, 3, 5, tzinfo=timezone(timedelta(hours=2)))
STEP, HOUR, DAY = timedelta(minutes=10), timedelta(hours=1), timedelta(days=1)


class FakeModel:
    """Refuses a prompt with ``BAD`` in it, or whatever ``refuses`` says."""

    def __init__(self) -> None:
        self.answer: Any = {}
        self.text: Callable[[str], str] = lambda _prompt: "They talked."
        self.refuses: Callable[[str], bool] = lambda prompt: "BAD" in prompt
        self.calls: list[tuple[str, str, bool]] = []  # source, prompt, whether it was answered

    def _take(self, contents: Any, source: str) -> str:
        prompt = contents[0]["parts"][0]["text"]
        refused = self.refuses(prompt)
        self.calls.append((source, prompt, not refused))
        if refused:
            raise GeminiBlockedError("no")
        return prompt

    async def generate_json(self, _system: str, contents: Any, _schema: Any, *, source: str, **_kw: Any) -> Any:
        self._take(contents, source)
        return self.answer

    async def generate_text(self, _system: str, contents: Any, *, source: str, **_kw: Any) -> TextAnswer:
        return TextAnswer(self.text(self._take(contents, source)))


class World:
    module: Any

    def __init__(self, tmp_path: Path) -> None:
        self.config = AppConfig()
        self.config.memory.summaries.guest_summary_every_turns = 30
        self.memory = MemoryStore(self.config, embedder=lambda _text: [1.0, 0.0], embedding_dim=2, base_dir=tmp_path)
        self.learned, self.dir, self.model = self.memory.learned, self.memory.memory_dir, FakeModel()
        self.now = NIGHT

    async def run(self, time: timedelta, module: Any) -> None:
        end = self.now + time
        while self.now < end:
            context = FeatureContext(self.config, self.model, None, self.memory, memory_dir=self.dir, logs_dir=self.memory.logs_dir)
            await (module.setup(context) if module is guest_summary else module.setup(context, schema=object())).tick(self.now)
            self.now += STEP

    # exchanges

    def talk(self, *texts: str) -> None:
        for text in texts:
            self.learned.log_turn(OWNER, text, "ok", self.now.isoformat())

    def waiting(self) -> list[str]:
        return [turn["user"] for turn in self.learned.waiting_turns(OWNER)]

    def summarised(self) -> Counter[str]:
        """What was in the prompts that were answered."""
        return Counter(line.split("User: ")[1] for _source, prompt, ok in self.model.calls if ok
                       for line in prompt.splitlines() if "User: " in line)

    # facts

    def facts(self, *texts: str) -> list[int]:
        return [self.memory.add_fact(text) for text in texts]

    def get(self, entry_id: int, name: str) -> Any:
        return self.memory.connection.execute(f"SELECT {name} FROM memory_entries WHERE id = ?", (entry_id,)).fetchone()[0]

    def forget(self, text: str) -> None:
        fact, = self.facts(text)
        apply_action(self.memory.connection, "forget", fact)
        self.memory.connection.execute("UPDATE memory_entries SET forgotten_at = ?", (self.now.astimezone(timezone.utc).isoformat(),))
        self.memory.connection.commit()

    def state(self, name: str) -> dict[str, Any]:
        return json.loads((self.dir / name).read_text(encoding="utf-8"))


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path)
    yield made
    made.memory.close()


TEXTS = [f"m{n}" for n in range(30)]


# ------------------------------------------------------------- the summary


@pytest.mark.parametrize("bad", [[0], [13], [29], [12, 13], [0, 29]])
async def test_an_exchange_that_is_refused_is_passed_over(world: World, bad: list[int]) -> None:
    texts = [f"BAD{n}" if n in bad else text for n, text in enumerate(TEXTS)]
    world.talk(*texts)
    await world.run(3 * DAY, guest_summary)
    world.talk(*(f"later{n}" for n in range(30)))  # what comes last is only certain once something gets through after it
    await world.run(3 * DAY, guest_summary)
    assert world.waiting() == [] and world.learned.summary(OWNER) == "They talked."
    assert world.summarised() == Counter([*(text for text in texts if "BAD" not in text), *(f"later{n}" for n in range(30))])
    assert len(world.model.calls) <= 14 * len(bad) and world.state("summary_state.json") == {}
    assert [prompt for _source, prompt, _ok in world.model.calls[:MAX_BLOCKED]] == [world.model.calls[0][1]] * MAX_BLOCKED


async def test_the_state_has_no_text_of_an_exchange(world: World) -> None:
    world.talk("BAD secret", *TEXTS)
    await world.run(4 * HOUR, guest_summary)
    while not world.state("summary_state.json")[OWNER]["aside"]:
        await world.run(STEP, guest_summary)
    assert "secret" not in (world.dir / "summary_state.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("before", [0, 5])
async def test_no_exchange_is_lost_while_everything_is_refused(world: World, before: int) -> None:
    """Also if some got through before that, in the middle of looking for a bad one."""
    world.talk("BAD", *TEXTS)
    await world.run(before * HOUR, guest_summary)
    world.model.refuses = lambda _prompt: True
    began = len(world.model.calls)
    await world.run(14 * DAY, guest_summary)
    assert len(world.waiting()) + world.summarised().total() == 31
    assert len(world.model.calls) - began <= 14 * 3 + 12
    world.model.refuses = lambda prompt: "BAD" in prompt
    world.talk(*(f"later{n}" for n in range(30)))
    await world.run(7 * DAY, guest_summary)
    assert world.waiting() == [] and set(world.summarised()) == {*TEXTS, *(f"later{n}" for n in range(30))}


async def test_no_exchange_is_lost_if_the_filters_are_moody_for_a_day(world: World) -> None:
    """An hour everything is refused, an hour nothing: all of it gets through in the end."""
    world.talk(*TEXTS)
    world.model.refuses = lambda _prompt: world.now < NIGHT + 12 * HOUR or world.now.hour % 7 == 0
    await world.run(5 * DAY, guest_summary)
    assert world.waiting() == [] and world.summarised() == Counter(TEXTS)


async def test_the_old_summary_can_be_what_is_refused(world: World) -> None:
    old = "BAD news in 2024. " + "Sister Ana. " * 150
    (world.dir / "summary.md").write_text(old[:SUMMARY_MAX_CHARS], encoding="utf-8")
    old = world.learned.summary(OWNER)
    world.talk(*TEXTS)
    await world.run(2 * DAY, guest_summary)
    assert world.waiting() == [] and world.summarised() == Counter(TEXTS)
    assert world.learned.summary(OWNER) == f"{old}\nSince then: They talked."
    world.model.text = lambda prompt: "Moved." if prompt.startswith(("Old summary:\nThey talked.\n", "Old summary:\nMoved.\n")) else "Lost."
    world.talk(*(f"later{n}" for n in range(30)))
    await world.run(2 * DAY, guest_summary)
    assert world.learned.summary(OWNER) == f"{old}\nSince then: Moved." and world.waiting() == []
    world.model.refuses, world.model.text = lambda _prompt: False, lambda prompt: "All." if "Ana" in prompt and "Moved." in prompt else "Lost."
    world.talk(*TEXTS)
    await world.run(DAY, guest_summary)
    assert world.learned.summary(OWNER) == "All."


async def test_the_forgotten_list_can_be_what_is_refused(world: World) -> None:
    world.forget("The user smokes BAD cigarettes.")
    (world.dir / "summary.md").write_text("Sister Ana.", encoding="utf-8")
    world.model.text = lambda prompt: "Sister Ana. They smoke cigarettes. They moved." if "Sister Ana." in prompt else "Lost."
    world.talk(*TEXTS)
    await world.run(2 * DAY, guest_summary)
    assert world.learned.summary(OWNER) == "Sister Ana. They moved."  # the model was not told, so it is cut out here
    assert world.waiting() == [] and world.summarised() == Counter(TEXTS) and len(world.model.calls) <= 12


async def test_a_guest_with_a_bad_exchange_does_not_hold_up_another(world: World) -> None:
    for n in range(30):
        world.learned.log_turn("42", f"BAD{n}", "ok")
        world.learned.log_turn("43", f"m{n}", "ok")
    await world.run(HOUR, guest_summary)
    assert world.learned.summary("43") == "They talked." and len(world.learned.waiting_turns("42")) == 30


# --------------------------------------------------------------- the facts


@pytest.mark.parametrize("sort_new_facts", [True, False])
@pytest.mark.parametrize("known", [False, True])
async def test_a_fact_that_is_refused_is_kept_and_left_out(world: World, sort_new_facts: bool, known: bool) -> None:
    world.config.consolidation.sort_new_facts = sort_new_facts
    world.facts(*(f"Old fact {n}" for n in range(60)))
    bad = world.facts("BAD fact") if known else []
    world.model.refuses = lambda _prompt: False
    await world.run(HOUR, consolidation)
    assert len(world.model.calls) == 1
    world.model.refuses = lambda prompt: "BAD" in prompt
    new = world.facts("Fact 1", "Fact 2") + (bad := bad or world.facts("BAD fact")) + world.facts("Fact 3")
    await world.run(3 * DAY, consolidation)
    assert len(world.model.calls) <= 30 and world.state("consolidation.json")["refused"] == bad
    before = len(world.model.calls)
    new += world.facts("Fact 4", "Fact 5")
    await world.run(3 * DAY, consolidation)
    assert all(ok and "BAD" not in prompt for _source, prompt, ok in world.model.calls[before:])
    assert 1 <= len(world.model.calls) - before <= 2
    assert all(world.get(fact, "consolidated_at") for fact in new)
    assert world.get(bad[0], "superseded_by") is None and world.get(bad[0], "content") == "BAD fact"
    assert set(world.state("consolidation.json")) == {"last_run", "failed_at", "refused"}


async def test_later_facts_do_not_wait_for_long(world: World) -> None:
    world.facts("Likes tea")
    await world.run(HOUR, consolidation)
    world.facts("BAD fact")
    good = []
    for number in range(14):
        good += world.facts(f"Fact {number}")
        await world.run(DAY, consolidation)
        assert number < 1 or all(world.get(fact, "consolidated_at") for fact in good)
    assert len(world.model.calls) <= 50


async def test_no_fact_is_marked_while_everything_is_refused(world: World) -> None:
    facts = world.facts(*(f"Fact {n}" for n in range(12)))
    await world.run(HOUR, consolidation)
    facts += world.facts("Fact 12", "Fact 13")
    world.model.refuses = lambda _prompt: True
    began = len(world.model.calls)
    await world.run(14 * DAY, consolidation)
    assert "refused" not in world.state("consolidation.json") and len(world.model.calls) - began <= 14 * 6 + 20
    world.model.refuses = lambda _prompt: False
    facts += world.facts("Fact 14")
    await world.run(4 * DAY, consolidation)
    assert all(world.get(fact, "consolidated_at") for fact in facts)
    last_source, last_prompt, _ok = [call for call in world.model.calls if call[0] == "consolidation"][-1]
    assert last_prompt.count("- id ") == len(facts) and "refused" not in world.state("consolidation.json")


async def test_the_nightly_pass_goes_on_without_a_forgotten_list_that_is_refused(world: World) -> None:
    world.learned.write_notes(["Smokes BAD cigarettes.", "Keep it short."])
    world.learned.write_notes(["Keep it short."])
    world.facts("Likes tea")
    world.forget("Smokes BAD cigarettes.")
    world.model.answer = {"notes_to_self": ["Smokes BAD cigarettes.", "Ask one thing."]}
    await world.run(DAY, consolidation)
    assert world.learned.notes() == "- Ask one thing."
    assert [ok for source, _prompt, ok in world.model.calls if source == "consolidation"] == [False] * MAX_BLOCKED + [True]
    world.facts("Likes coffee")
    await world.run(DAY, consolidation)
    assert world.model.calls[-1][2] and len(world.model.calls) <= MAX_BLOCKED + 4  # it need not be found out again every night
    world.model.refuses = lambda _prompt: False
    await world.run(7 * DAY, consolidation)
    world.facts("Likes cake")
    await world.run(DAY, consolidation)
    assert "BAD" in [prompt for source, prompt, _ok in world.model.calls if source == "consolidation"][-1]  # and then it is told again


async def test_notes_that_are_refused_stay_and_the_facts_are_tidied(world: World) -> None:
    world.learned.write_notes(["BAD note."])
    fact, = world.facts("Likes tea")
    world.model.answer = {"notes_to_self": ["New."], "topics": [{"id": fact, "topics": ["drinks"]}]}
    await world.run(2 * DAY, consolidation)
    assert world.learned.notes() == "- BAD note." and world.get(fact, "topics") == '["drinks"]'
    assert world.model.calls[-1][2] and "refused" not in world.state("consolidation.json")
