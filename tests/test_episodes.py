"""Notes on earlier conversations. Offline: a scripted model, a temporary folder, a clock the test sets."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any

import pytest

from core.backups import MEMORY_FILES
from core.brain import WEB_ANSWER, CompanionBrain
from core.config import AppConfig
from core.features import brain_ui, episodes
from core.features._registry import FEATURES, FeatureContext
from core.features.brain_ui import apply_action
from core.features.episodes import EPISODE_PROMPT, LONG, MIN_EXCHANGES, PART, PAUSE, Episodes, episodes_block, setup
from core.history import ChatHistory
from core.memory import FORGOTTEN, MemoryStore

ZONE = timezone(timedelta(hours=2))
START = datetime(2026, 12, 23, 18, 0, tzinfo=ZONE)
MINUTE, HOUR, DAY = timedelta(minutes=1), timedelta(hours=1), timedelta(days=1)
SUBJECTS = ("laptop", "exam", "cat", "smokes", "guitar")


def embed(text: str) -> list[float]:
    """One direction per subject, so that two texts are alike if they are about the same one."""
    found = [1.0 if subject in text.lower() else 0.0 for subject in SUBJECTS]
    return [*found, 0.0 if any(found) else 1.0]


class FakeModel:
    def __init__(self) -> None:
        self.points: Any = [point("The user talked.")]
        self.error: Exception | None = None
        self.during: Callable[[], Any] | None = None  # what happens while the model is thinking
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def generate_json(self, system: str, contents: Any, _schema: Any, image: Any = None, **kw: Any) -> Any:
        self.calls.append((system, contents[-1]["parts"][0]["text"], kw))
        if self.during is not None:
            self.during()
        if self.error is not None:
            raise self.error
        return {"points": self.points}


class FakeQuota:
    allowed = True

    def can_proactive(self, _now: datetime | None = None) -> bool:
        return self.allowed


def point(text: Any, exchanges: Any = (1,), kind: Any = "topic") -> dict[str, Any]:
    return {"exchanges": list(exchanges), "kind": kind, "text": text}


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.config = AppConfig()
        self.now = START
        self.memory = MemoryStore(self.config, embedder=embed, embedding_dim=len(SUBJECTS) + 1, base_dir=tmp_path)
        self.learned = self.memory.learned
        self.history = ChatHistory(tmp_path / "history", clock=lambda: self.now)
        self.chat = self.history.create_chat("Companion")
        self.model, self.quota = FakeModel(), FakeQuota()
        self.learned.episodes_path.touch()  # not the first start
        self.restart()

    def restart(self) -> None:
        self.feature: Episodes = setup(
            FeatureContext(self.config, self.model, self.history, self.memory, memory_dir=self.memory.memory_dir,
                           logs_dir=self.memory.logs_dir, quota=self.quota),
            schema=object(),
        )

    def talk(self, count: int, text: str = "message", chat: str | None = None, start: datetime | None = None) -> None:
        """``count`` exchanges, a minute apart. The clock is at the last one then."""
        self.now = start or self.now
        for number in range(1, count + 1):
            self.now += MINUTE
            self.learned.log_exchange(chat or self.chat, f"{text} {number}", f"reply {number}", self.now.isoformat())

    async def later(self, by: timedelta) -> list[dict[str, Any]]:
        self.now += by
        await self.feature.tick(self.now)
        return self.learned.episodes()

    def episode(self, *points: str, ago: timedelta = DAY, chat: str = "other") -> None:
        at = (self.now - ago).isoformat()
        self.learned.add_episode({"chat_id": chat, "start": at, "end": at, "exchanges": 5, "points": list(points)})

    async def block(self, query: str = "hello", visible_since: datetime | None = None) -> str:
        await self.feature.tick(self.now)  # puts the points into the database
        return episodes_block(self.memory, query, self.now, self.chat, visible_since)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path)
    yield made
    made.memory.close()


# ------------------------------------------------------ when, and what of it


async def test_a_conversation_is_noted_once_it_is_over(world: World) -> None:
    world.talk(5)
    assert await world.later(44 * MINUTE) == [] and world.model.calls == []
    (episode,) = await world.later(2 * MINUTE)
    assert episode == {
        "chat_id": world.chat, "start": (START + MINUTE).isoformat(), "end": (START + 5 * MINUTE).isoformat(),
        "exchanges": 5, "points": ["The user talked."],
    }
    (system, text, kw), = world.model.calls
    assert system == EPISODE_PROMPT and kw["source"] == "episode"
    assert 'e1 | Wednesday 2026-12-23 18:01\n  User: "message 1"\n  Neuro: "reply 1"\n' in text and "e5 |" in text and "e6" not in text
    assert world.learned.waiting_exchanges() == []
    await world.later(DAY)
    assert len(world.model.calls) == 1


async def test_a_few_words_are_part_of_the_next_conversation_or_nothing(world: World) -> None:
    world.talk(MIN_EXCHANGES - 1, "short")
    assert await world.later(2 * HOUR) == [] and world.model.calls == []
    world.talk(2, "more")
    (episode,) = await world.later(HOUR)
    assert episode["exchanges"] == MIN_EXCHANGES + 1 and '"short 1"' in world.model.calls[0][1]
    world.talk(1, "alone")
    await world.later(DAY)
    assert len(world.model.calls) == 1 and world.learned.waiting_exchanges() == []


async def test_the_beginning_of_a_long_one_is_noted_while_it_goes_on(world: World) -> None:
    world.talk(LONG - 1)
    assert await world.later(MINUTE) == []
    world.talk(1)
    (episode,) = await world.later(MINUTE)
    assert episode["exchanges"] == PART and len(world.learned.waiting_exchanges()) == LONG - PART
    world.model.points = [point("The user went on.")]
    first, second = await world.later(HOUR)
    assert second["exchanges"] == LONG - PART and second["start"] > first["end"]
    assert "Already noted:\n- The user talked." in world.model.calls[1][1]


async def test_two_chats_are_two_conversations(world: World) -> None:
    other = world.history.create_chat("Other")
    world.talk(4, "here")
    world.talk(4, "there", other, START)
    await world.later(HOUR)
    await world.later(PAUSE - MINUTE)
    assert len(world.model.calls) == 1  # not both at once
    here, there = await world.later(MINUTE)
    assert (here["chat_id"], there["chat_id"]) == (world.chat, other) and "there" not in world.model.calls[0][1]
    assert world.learned.waiting_exchanges() == []


async def test_nothing_without_quota_or_when_switched_off(world: World) -> None:
    world.talk(5)
    world.quota.allowed = False
    assert await world.later(HOUR) == []
    world.quota.allowed, world.config.memory.summaries.enabled = True, False
    assert await world.later(HOUR) == [] and world.model.calls == []
    world.config.memory.summaries.enabled = True
    assert len(await world.later(HOUR)) == 1


async def test_a_deleted_chat_is_not_noted_any_more(world: World) -> None:
    world.talk(5)
    world.history.delete_chat(world.chat)
    assert await world.later(HOUR) == [] and world.model.calls == [] and world.learned.waiting_exchanges() == []


# ------------------------------------------------------- failures, restarts


@pytest.mark.parametrize("bad", [None, "text", 3])
async def test_a_failure_loses_nothing_and_does_not_hold_up_the_next(world: World, bad: Any) -> None:
    world.talk(5, "first")
    world.model.points = bad
    if bad is None:
        world.model.error = RuntimeError("503")
    assert await world.later(HOUR) == [] and len(world.learned.waiting_exchanges()) == 5
    world.talk(5, "second")
    world.model.points, world.model.error = [point("The user talked.")], None
    world.feature._failed = {key: (times, at + DAY) for key, (times, at) in world.feature._failed.items()}  # still waiting
    assert len(await world.later(HOUR)) == 1 and "second 1" in world.model.calls[-1][1]
    assert len(await world.later(2 * DAY)) == 2 and "first 1" in world.model.calls[-1][1]
    logged = [json.loads(line) for line in world.feature.log_path.read_text(encoding="utf-8").splitlines()]
    assert [entry["ok"] for entry in logged] == [False, True, True] and "message" not in str(logged)


async def test_a_failure_waits_longer_each_time(world: World) -> None:
    world.talk(5)
    world.model.error = RuntimeError("503")
    await world.later(HOUR)
    for wait in (1, 2, 4, 8, 16, 24, 24):
        calls = len(world.model.calls)
        await world.later(wait * HOUR - MINUTE)
        assert len(world.model.calls) == calls
        await world.later(MINUTE)
        assert len(world.model.calls) == calls + 1


async def test_a_restart_neither_repeats_nor_skips(world: World) -> None:
    world.talk(5)
    waiting = world.learned.waiting_exchanges()
    world.restart()
    assert len(await world.later(HOUR)) == 1
    world.learned.replace_waiting(waiting)  # as if it had stopped between the two files
    world.restart()
    await world.later(HOUR)
    assert len(world.model.calls) == 1 and world.learned.waiting_exchanges() == []


async def test_what_is_said_meanwhile_stays(world: World) -> None:
    world.talk(5)
    world.model.during = lambda: world.talk(1, "meanwhile")
    await world.later(HOUR)
    assert [item["user"] for item in world.learned.waiting_exchanges()] == ["meanwhile 1"]


async def test_damaged_files(world: World) -> None:
    world.episode("The user has a laptop.")
    with world.learned.episodes_path.open("a", encoding="utf-8") as f:
        f.write('{"chat_id": "x", "poi')  # a power cut
    path = world.memory.memory_dir / "episodes_waiting.jsonl"
    world.talk(2)
    with path.open("a", encoding="utf-8") as f:
        f.write('[1]\n{"ts": "never", "chat_id": "x"}\nnot json\n')
    world.talk(3)
    found = await world.later(HOUR)
    assert [episode["points"] for episode in found] == [["The user has a laptop."], ["The user talked."]]
    assert "e5 |" in world.model.calls[0][1]


# --------------------------------------------------------------- the answer


async def test_only_points_with_evidence_are_kept(world: World) -> None:
    world.model.points = [
        point("The user has an exam.", [2, 99]), point("Made up.", [99]), point("No proof.", []), point("Unknown.", kind="rumour"),
        point(" "), point(7), "text", point("x" * 300), point("The user has an exam."),
        point("The user will look at  guitars\non 27 December.", [3], "open"),
    ]
    world.talk(5)
    (episode,) = await world.later(HOUR)
    assert episode["points"] == ["The user has an exam.", "Still open: The user will look at guitars on 27 December."]


async def test_a_conversation_about_nothing_is_not_asked_again(world: World) -> None:
    world.model.points = []
    world.talk(5)
    assert [episode["points"] for episode in await world.later(HOUR)] == [[]]
    await world.later(DAY)
    assert len(world.model.calls) == 1 and await world.block() == ""


# --------------------------------------------------------- the first start


async def test_the_first_start_takes_the_last_conversations_from_the_history(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(episodes, "BACKFILL_CONVERSATIONS", 5)
    world.learned.episodes_path.unlink()
    scene = world.history.create_roleplay_chat("Scene", "a ship")
    for number in range(8):
        world.now += 2 * HOUR
        for text in (f"talk {number}", "/mood", "b", "c", "d"):
            world.history.append(world.chat, "user", text)
            world.history.append(world.chat, "assistant", f"answer to {text}")
        world.history.append(world.chat, "assistant", "still there?")
        world.history.append(scene, "user", "the ship sinks")
        world.history.append(scene, "assistant", "glug")
    world.now += MINUTE
    world.talk(1, "since the update")
    for _ in range(20):
        await world.later(10 * MINUTE)
    texts = [text for _system, text, _kw in world.model.calls]
    assert len(texts) == episodes.BACKFILL_CONVERSATIONS and "talk 3" in texts[0] and "talk 7" in texts[-1]
    assert "since the update" in texts[-1] and world.learned.waiting_exchanges() == []
    assert not any(word in text for text in texts for word in ("/mood", "ship", "still there", "talk 2"))


async def test_a_damaged_chat_does_not_stop_the_first_start(world: World) -> None:
    world.learned.episodes_path.unlink()
    (world.history.base_dir / "2026-01-01-0000.jsonl").write_bytes(b"\xff\xfe\n")
    world.talk(5)
    assert len(await world.later(HOUR)) == 1


async def test_the_first_start_is_capped_and_an_empty_history_is_fine(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(episodes, "BACKFILL_EXCHANGES", 100)
    world.learned.episodes_path.unlink()
    assert await world.later(MINUTE) == [] and world.learned.episodes_path.exists()
    world.learned.episodes_path.unlink()
    for number in range(150):
        world.now += MINUTE
        world.history.append(world.chat, "user", f"message {number}")
        world.history.append(world.chat, "assistant", "ok")
    world.quota.allowed = False
    await world.later(MINUTE)
    waiting = world.learned.waiting_exchanges()
    assert len(waiting) == episodes.BACKFILL_EXCHANGES and waiting[-1]["user"] == "message 149"


# --------------------------------------------------------------- the prompt


async def test_the_latest_are_in_the_prompt_with_their_day(world: World) -> None:
    for ago in (400 * DAY, 9 * DAY, 3 * DAY, DAY, HOUR):
        world.episode(f"Point {ago.days}.", f"Another {ago.days}.", ago=ago)
    assert await world.block() == (
        "- 18 November 2025 (400 days ago): Point 400. Another 400.\n- 14 December (9 days ago): Point 9. Another 9.\n"
        "- Sunday, 20 December (3 days ago): Point 3. Another 3.\n- yesterday, 18:00: Point 1. Another 1.\n"
        "- today, 17:00: Point 0. Another 0."
    )


async def test_what_is_still_in_the_prompt_is_left_out(world: World) -> None:
    world.episode("Here.", ago=HOUR, chat=world.chat)
    world.episode("There.", ago=HOUR)
    assert await world.block(visible_since=world.now - HOUR + MINUTE) == "- today, 17:00: There."  # answered a minute later
    assert "Here." in await world.block(visible_since=world.now - MINUTE)


async def test_there_is_a_limit_to_the_latest(world: World) -> None:
    for number in range(30):
        world.episode(*(f"{number} {letter * 200}" for letter in "abcde"), ago=(40 - number) * DAY)
    block = await world.block()
    assert len(block) <= episodes.LATEST_MAX_CHARS + 10 and "29 a" in block and "20 a" not in block


async def test_an_older_one_comes_back_when_it_is_about_the_same(world: World) -> None:
    world.episode("The user wants a laptop.", "The user felt tired.", ago=60 * DAY)
    for number in range(episodes.LATEST_MAX):
        world.episode(f"Nothing much {number}.", ago=(20 - number) * DAY)
    assert "laptop" not in await world.block("my guitar") and "laptop" not in await world.block("")
    lines = (await world.block("which laptop was it?")).splitlines()
    assert lines[0] == "- 24 October (60 days ago): The user wants a laptop. The user felt tired."
    assert len(lines) == episodes.LATEST_MAX + 1
    assert (await world.block("nothing much")).count("much 5") == 1  # one that is there already is not there twice


async def test_a_line_that_was_removed_by_hand_is_gone(world: World) -> None:
    world.episode("The user wants a laptop.")
    assert "laptop" in await world.block("laptop")
    world.learned.episodes_path.write_text("", encoding="utf-8")
    assert await world.block("laptop") == ""


async def test_episodes_never_take_the_place_of_facts(world: World) -> None:
    fact = world.memory.add_fact("The user has a cat.")
    for number in range(20):
        world.episode(f"The user talked about the cat {number}.")
    await world.block()
    assert [item["id"] for item in world.memory.retrieve("my cat", speaker_id="owner")] == [fact]
    assert world.memory.turn_count() == 0


# ---------------------------------------------------------------- forgetting


async def test_what_was_forgotten_does_not_come_back(world: World) -> None:
    assert FORGOTTEN == brain_ui.FORGOTTEN
    fact = world.memory.add_fact("The user smokes.")
    world.episode("The user smokes a lot.", "The user has an exam.", ago=30 * DAY)
    assert "smokes" in await world.block()
    apply_action(world.memory.connection, "forget", fact)
    assert await world.block("so who smokes") == "- 23 November (30 days ago): The user has an exam."
    world.talk(5)
    await world.later(HOUR)
    text = world.model.calls[0][1]
    assert 'Forgotten on purpose:\n- "The user smokes."' in text and "smokes a lot" not in text
    apply_action(world.memory.connection, "restore", fact)
    assert "smokes a lot" in await world.block()


async def test_told_again_it_counts_again(world: World) -> None:
    apply_action(world.memory.connection, "forget", world.memory.add_fact("The user smokes."))
    world.episode("The user smokes a lot.")
    assert await world.block() == ""
    world.memory.add_fact("The user smokes.")
    assert "smokes" in await world.block()


async def test_what_is_hidden_is_right_after_every_change(world: World) -> None:
    """It is worked out step by step, because comparing everything with everything takes too long for a turn."""
    memory, facts = world.memory, [world.memory.add_fact(f"The user: {subject}.") for subject in SUBJECTS]
    apply_action(memory.connection, "forget", facts[0])
    apply_action(memory.connection, "forget", facts[1])

    def hidden() -> str:
        found = memory.forgotten_episode_points()
        fresh = MemoryStore(world.config, embedder=embed, embedding_dim=len(SUBJECTS) + 1, base_dir=memory.memory_dir.parent)
        assert found == fresh.forgotten_episode_points()
        fresh.close()
        return " ".join(sorted(found))

    assert hidden() == ""
    for text in ("laptop 1", "cat 1", "exam 1"):
        memory.add_episode_point(text, START.isoformat())
    assert hidden() == "exam 1 laptop 1"
    memory.add_episode_point("laptop 2", START.isoformat())
    assert hidden() == "exam 1 laptop 1 laptop 2"
    apply_action(memory.connection, "restore", facts[0])
    assert hidden() == "exam 1"
    memory.add_episode_point("laptop 3", START.isoformat())  # while the fact counts
    apply_action(memory.connection, "forget", facts[2])
    assert hidden() == "cat 1 exam 1"
    apply_action(memory.connection, "forget", facts[0])
    assert hidden() == "cat 1 exam 1 laptop 1 laptop 2 laptop 3"


# ----------------------------------------------------------------- the brain


class Tools:
    web = False

    def declarations(self, _caller: Any) -> list[Any]:
        return []

    def already_done(self, _caller: Any) -> str:
        return ""

    def read_the_web(self, _turn_id: str) -> bool:
        return self.web


class ChatModel:
    def __init__(self) -> None:
        self.systems: list[str] = []

    async def generate_json(self, system: str, *_args: Any, **_kw: Any) -> dict[str, Any]:
        self.systems.append(system)
        return {"reply": "from a page", "mood_delta": {}, "new_memory": None, "react": None}

    async def generate_json_with_tools(self, system: str, *_args: Any, **_kw: Any) -> dict[str, Any]:
        return await self.generate_json(system)


async def test_the_brain_notes_the_owners_words_only(world: World) -> None:
    model, tools = ChatModel(), Tools()
    brain = CompanionBrain(world.config, model, world.history, world.memory, mood_path=world.memory.memory_dir / "mood.json",
                           clock=lambda: world.now, schema=object(), tools=tools)
    world.episode("The user wants a laptop.")
    scene = world.history.create_roleplay_chat("Scene", "a ship")
    guest = {"id": 42, "name": "Sam", "is_owner": False}
    await brain.companion_turn("hi", world.chat)
    await brain.companion_turn("look", world.chat, input_source="watch")
    await brain.companion_turn("the ship sinks", scene)
    await brain.companion_turn("i am sam", world.chat, input_source="discord", speaker=guest)
    await brain.record_turns(world.chat, [{"role": "user", "content": "/mood"}, {"role": "assistant", "content": "fine"}], guest)
    tools.web = True
    await brain.companion_turn("look it up", world.chat)
    assert [(item["user"], item["neuro"]) for item in world.learned.waiting_exchanges()] == [("hi", "from a page"), ("look it up", WEB_ANSWER)]
    assert world.learned.waiting_exchanges()[0] | {"user": "", "neuro": ""} == {
        "ts": START.isoformat(), "chat_id": world.chat, "user": "", "neuro": "",
    }
    assert world.learned.waiting_turns("owner")[-1]["neuro"] == WEB_ANSWER
    has = ["[Earlier conversations]" in system and "yesterday, 18:00: The user wants a laptop." in system for system in model.systems]
    assert has == [True, True, False, False, True]


def test_it_is_a_feature_and_in_the_backups() -> None:
    assert "episodes" in FEATURES and {"episodes.jsonl", "episodes_waiting.jsonl"} <= set(MEMORY_FILES)
