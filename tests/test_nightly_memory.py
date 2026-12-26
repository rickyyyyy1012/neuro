"""What the nightly passes may forget, and what they may not: corrections, forgotten facts, curiosity, retries. Offline."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any

import pytest

from core.config import AppConfig
from core.features import consolidation, reflection
from core.features._registry import FeatureContext
from core.features._retry import OFFLINE_TRIES, Backoff, is_offline
from core.features.brain_ui import apply_action
from core.features.consolidation import read_forgotten
from core.features.reflection import FACTS_MAX_CHARS, MAX_BLOCKED, build_input
from core.learned import IMPRESSION, MAX_LESSONS, MAX_OFFERS, MAX_QUESTIONS, OWNER, QUESTION_MAX_DAYS, Learned
from core.memory import MemoryStore
from providers.gemini import GeminiBlockedError, GeminiError

NIGHT = datetime(2026, 12, 23, 3, 5, tzinfo=timezone(timedelta(hours=2)))
HOUR, DAY, MINUTE = timedelta(hours=1), timedelta(days=1), timedelta(minutes=1)


def _embed(text: str) -> list[float]:
    return [1.0, 0.0] if "cat" in text else [0.0, 1.0]


def _store(tmp_path: Path) -> MemoryStore:
    return MemoryStore(AppConfig(), embedder=_embed, embedding_dim=2, base_dir=tmp_path)


class FakeModel:
    def __init__(self) -> None:
        self.answer: Any = {}
        self.fail: Callable[[str], Exception | None] = lambda _text: None
        self.texts: list[str] = []

    async def generate_json(self, _system: str, contents: Any, _schema: Any, **_kw: Any) -> Any:
        self.texts.append(contents[0]["parts"][0]["text"])
        if (error := self.fail(self.texts[-1])) is not None:
            raise error
        return self.answer


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.memory = _store(tmp_path)
        self.learned, self.model = self.memory.learned, FakeModel()
        self.restart()

    def restart(self) -> None:
        context = FeatureContext(AppConfig(), self.model, None, self.memory, memory_dir=self.memory.memory_dir,
                                 logs_dir=self.memory.logs_dir, clock=lambda: NIGHT)
        self.consolidation = consolidation.setup(context, schema=object())
        self.reflection = reflection.setup(context, schema=object())

    def forget(self, entry_id: int, at: datetime | None = None) -> None:
        apply_action(self.memory.connection, "forget", entry_id)
        if at is not None:
            self.memory.connection.execute(
                "UPDATE memory_entries SET forgotten_at = ? WHERE id = ?", (at.astimezone(timezone.utc).isoformat(), entry_id))
            self.memory.connection.commit()

    async def consolidate(self, now: datetime = NIGHT, **answer: Any) -> None:
        self.model.answer = answer
        await self.consolidation.tick(now)

    def say(self, *texts: str, at: datetime = NIGHT - 4 * HOUR) -> None:
        for text in texts:
            self.learned.log_for_reflection(text, "ok", at.isoformat())


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = World(tmp_path)
    yield made
    made.memory.close()


def _offline() -> GeminiError:
    error = GeminiError("Gemini request failed")
    error.__cause__ = type("ConnectError", (Exception,), {})("no network")
    return error


# ------------------------------------------------------------- the database


def _database_before_forgotten_at(tmp_path: Path) -> list[tuple[Any, ...]]:
    """``vectors.db`` as the version before made it, with its very own statements. Returns its rows."""
    import sqlite_vec

    folder = tmp_path / "memory"
    folder.mkdir()
    with closing(sqlite3.connect(folder / "vectors.db")) as conn:
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.executescript("""
            CREATE TABLE memory_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, role TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'turn',
                content TEXT NOT NULL, speaker_id TEXT NOT NULL DEFAULT 'owner');
            ALTER TABLE memory_entries ADD COLUMN importance REAL DEFAULT 1.5;
            ALTER TABLE memory_entries ADD COLUMN last_retrieved TEXT;
            ALTER TABLE memory_entries ADD COLUMN retrieve_count INTEGER DEFAULT 0;
            ALTER TABLE memory_entries ADD COLUMN superseded_by TEXT;
            ALTER TABLE memory_entries ADD COLUMN topics TEXT;
            ALTER TABLE memory_entries ADD COLUMN category TEXT;
            ALTER TABLE memory_entries ADD COLUMN consolidated_at TEXT;
            CREATE TABLE relations (src_id TEXT, dst_id TEXT, relation TEXT, created_at TEXT, PRIMARY KEY (src_id, dst_id, relation));
            CREATE VIRTUAL TABLE memory_vectors USING vec0(entry_id INTEGER PRIMARY KEY, embedding FLOAT[2] distance_metric=cosine);
            INSERT INTO relations VALUES ('1', '2', 'because of', 'x');
        """)
        late = (NIGHT + 900 * DAY).isoformat()
        for number, (kind, content, gone) in enumerate([
            ("fact", "Has a cat", "manual"), ("fact", "Likes tea", None), ("fact", "Liked tea", "2"),
            ("episode", "The user fed the cat.", None), ("turn", "hello", None),
        ], 1):
            conn.execute("INSERT INTO memory_entries (ts, role, kind, content, superseded_by) VALUES (?, 'system', ?, ?, ?)",
                         (late, kind, content, gone))
            conn.execute("INSERT INTO memory_vectors VALUES (?, ?)", (number, json.dumps(_embed(content))))
        conn.commit()
        return conn.execute("SELECT * FROM memory_entries").fetchall()


def test_a_database_from_before_is_upgraded_and_behaves_as_it_did(tmp_path: Path) -> None:
    rows = _database_before_forgotten_at(tmp_path)
    first_copy = tmp_path / "memory" / "vectors.db.pre-consolidation.bak"
    first_copy.write_text("the copy from long ago", encoding="utf-8")
    copy = tmp_path / "memory" / "vectors.db.pre-forgotten.bak"

    store = _store(tmp_path)
    assert store.connection.execute("SELECT * FROM memory_entries").fetchall() == [(*row, None) for row in rows]
    assert store.vector_count() == 5 and store.connection.execute("SELECT COUNT(*) FROM relations").fetchone() == (1,)
    assert store.forgotten_episode_points() == {"The user fed the cat."}  # whenever that was
    assert read_forgotten(store.connection) == ["Has a cat"]
    apply_action(store.connection, "restore", 1)
    assert store.forgotten_episode_points() == set()
    store.close()

    with closing(sqlite3.connect(copy)) as old:
        assert old.execute("SELECT * FROM memory_entries").fetchall() == rows
    assert first_copy.read_text(encoding="utf-8") == "the copy from long ago"
    copy.unlink()
    _store(tmp_path).close()
    assert not copy.exists()


def test_an_upgrade_that_fails_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = _database_before_forgotten_at(tmp_path)
    counts = iter([5, 5, 4])
    monkeypatch.setattr("core.memory._entry_count", lambda _conn: next(counts))
    with pytest.raises(RuntimeError, match="undone"):
        _store(tmp_path)
    with closing(sqlite3.connect(tmp_path / "memory" / "vectors.db")) as conn:
        assert conn.execute("SELECT * FROM memory_entries").fetchall() == rows


def test_only_what_was_said_before_the_forgetting_is_hidden(world: World) -> None:
    memory = world.memory
    fact = memory.add_fact("Has a cat")
    now = datetime.now(timezone.utc)
    memory.add_episode_point("The cat was ill.", (now - DAY).isoformat())
    world.forget(fact)
    memory.add_episode_point("The user adopted a second cat.", (now + DAY).isoformat())
    assert memory.forgotten_episode_points() == {"The cat was ill."}
    memory.add_episode_point("An old cat.", (now - DAY).isoformat())  # added to what is known already
    memory.add_episode_point("A new cat.", (now + DAY).isoformat())
    assert memory.forgotten_episode_points() == {"The cat was ill.", "An old cat."}
    apply_action(memory.connection, "restore", fact)
    world.forget(fact, now + 2 * DAY)  # forgotten again, later
    assert len(memory.forgotten_episode_points()) == 4


def test_the_facts_that_always_matter(world: World) -> None:
    memory = world.memory
    names = ("dull", "vital", "vital too", "pinned", "gone", "theirs", "unpinned")
    ids = {name: memory.add_fact(name, "42" if name == "theirs" else OWNER) for name in names}
    for name, importance, topics in (("vital", 3.0, None), ("vital too", 3.0, "[broken"), ("pinned", 2.0, '["x", "pinned"]'),
                                     ("gone", 5.0, None), ("theirs", 5.0, None), ("unpinned", 2.9, '["unpinned"]')):
        memory.connection.execute("UPDATE memory_entries SET importance = ?, topics = ? WHERE id = ?", (importance, topics, ids[name]))
    memory.connection.commit()
    world.forget(ids["gone"])
    assert [fact["content"] for fact in memory.core_facts(OWNER)] == ["pinned", "vital too", "vital"]
    assert [fact["content"] for fact in memory.core_facts(OWNER, 1)] == ["pinned"] and memory.core_facts(OWNER, 0) == []
    assert memory.core_facts("42")[0].keys() == {"id", "ts", "role", "kind", "content"}


def test_a_summary_in_another_encoding_is_still_read(world: World) -> None:
    world.memory.summary_path.write_bytes("Likes caf\u00e9s.".encode("cp1252"))
    assert world.memory.read_summary() == "Likes caf\ufffds."
    world.memory.summary_path.unlink()
    assert world.memory.read_summary() == ""


# ---------------------------------------------------------------- lessons


def test_what_the_owner_said_outlives_her_own_conclusions(tmp_path: Path) -> None:
    learned, said = Learned(tmp_path), "Do not end every message with a question."
    learned.change_lessons([said], [])
    for night in range(20):
        learned.change_lessons([f"Do {night}a.", f"Do {night}b."], [], inferred=True)
    learned.change_lessons(["Do end every message with a question."], [said], inferred=True)
    assert learned.lessons()[0] == said and len(learned.lessons()) == MAX_LESSONS and learned.corrections() == [said]
    assert learned.lessons()[-1] == "Do 19b."
    learned.change_lessons(["Do end every message with a question."], [])  # they changed their mind
    assert learned.corrections() == ["Do end every message with a question."] and said not in learned.lessons()


def test_a_lessons_file_from_before_or_edited_by_hand(tmp_path: Path) -> None:
    path = tmp_path / "reflections" / "lessons.md"
    path.parent.mkdir()
    path.write_text("- Do use puns.\n\nDo be brief.\n-  [You said]  Do not shout.\n[you said]\n", encoding="utf-8")
    learned = Learned(tmp_path)
    assert learned.lessons() == ["Do use puns.", "Do be brief.", "Do not shout."] and learned.corrections() == ["Do not shout."]
    learned.change_lessons(["Do sing."], ["Do use puns.", "Do not shout."], inferred=True)
    assert path.read_text(encoding="utf-8") == "- Do be brief.\n- [you said] Do not shout.\n- Do sing.\n"


async def test_the_reflection_cannot_drop_a_correction(world: World) -> None:
    world.learned.change_lessons(["Do not shout."], [])
    world.learned.change_lessons(["Do use puns."], [], inferred=True)
    world.say(*(f"m{n}" for n in range(10)))
    world.model.answer = {"drop_lessons": [1, 2]}
    await world.reflection.tick(NIGHT)
    assert "1. Do not shout. (their own words)\n2. Do use puns.\n" in world.model.texts[0]
    assert world.learned.lessons() == ["Do not shout."]


# -------------------------------------------------------------- forgetting


async def test_a_forgetting_makes_the_next_pass_rewrite_the_notes(world: World) -> None:
    fact = world.memory.add_fact("Is afraid of spiders.")
    await world.consolidate(NIGHT)
    world.learned.write_relationship(OWNER, "Teases them because of the spiders.")
    world.learned.write_curiosity({OWNER: ["Why spiders?", "What now?"]})
    world.learned.write_notes(["Someone is afraid of spiders, so be kind."])
    await world.consolidate(NIGHT + DAY)
    assert len(world.model.texts) == 1  # nothing new
    world.forget(fact, NIGHT + DAY)
    await world.consolidate(
        NIGHT + 2 * DAY, relationship_notes=[{"speaker_id": OWNER, "note": "Old friends."}],
        old_questions=[{"speaker_id": OWNER, "question": "why spiders?"}, {"speaker_id": OWNER, "question": "Never there"}],
    )
    assert 'Forgotten on purpose: ["Is afraid of spiders."]' in world.model.texts[1]
    assert "Teases them because of the spiders." in world.model.texts[1]  # although no fact is left
    assert world.learned.relationship(OWNER) == "Old friends." and world.learned.curiosity() == {OWNER: ["What now?"]}
    assert world.learned.notes() == ""
    await world.consolidate(NIGHT + 3 * DAY)
    assert len(world.model.texts) == 2  # once is enough


async def test_what_was_forgotten_does_not_come_back_into_a_note(world: World) -> None:
    fact = world.memory.add_fact("Is afraid of spiders.")
    world.memory.add_fact("Has a cat")
    world.forget(fact)
    await world.consolidate(
        relationship_notes=[{"speaker_id": OWNER, "note": "Is afraid of spiders and proud."}], notes_to_self=["One is afraid of spiders"],
        curiosity=[{"speaker_id": OWNER, "question": "Who else is afraid of spiders?"}],
    )
    assert world.learned.relationship(OWNER) == "" and world.learned.notes() == "" and world.learned.curiosity() == {}


async def test_a_forgetting_costs_no_request_if_nothing_was_written(world: World) -> None:
    world.forget(world.memory.add_fact("Has a cat"))
    await world.consolidate(NIGHT)
    assert world.model.texts == []


def test_the_last_forgotten_comes_first_and_facts_before_points(world: World) -> None:
    old, new, again = (world.memory.add_fact(f"fact {name}") for name in ("old", "new", "again"))
    for number in range(40):
        world.memory.add_episode_point(f"point {number}", NIGHT.isoformat())
    world.memory.hide_episode_points([f"point {number}" for number in range(40)], True)
    for entry_id, hours in ((new, 1), (again, 2), (old, 3)):
        world.forget(entry_id, NIGHT + hours * HOUR)
    world.memory.add_fact("fact again")  # they told her again
    conn = world.memory.connection
    every = read_forgotten(conn, max_chars=None)
    assert every[:3] == ["fact old", "fact new", "point 39"] and len(every) == 42
    assert read_forgotten(conn, max_chars=30) == ["fact old", "fact new"] and read_forgotten(conn, "42") == []


# -------------------------------------------------------------- curiosity


def test_questions_take_turns_and_one_that_never_fits_goes(tmp_path: Path) -> None:
    learned = Learned(tmp_path)
    learned.write_curiosity({OWNER: ["Why apples?", "Why pears?"], "42": ["Why plums?"]})
    offered = []
    for _ in range(4):
        offered.append(Learned(tmp_path).next_question(OWNER))  # reading changes nothing
        learned.next_question(OWNER)
        learned.answered(OWNER, "Fine.")
    assert offered == ["Why apples?", "Why pears?"] * 2
    learned.answered(OWNER, "Fine.")  # it was not in that prompt
    for _ in range(2 * MAX_OFFERS - 4):
        assert learned.next_question(OWNER)
        learned.answered(OWNER, "Fine.")
    assert learned.curiosity() == {"42": ["Why plums?"]}


def test_a_question_asked_some_turns_after_its_offer_is_gone(tmp_path: Path) -> None:
    learned = Learned(tmp_path)
    learned.write_curiosity({OWNER: ["Why apples?", "Why pears?"]})
    learned.next_question(OWNER)
    learned.answered(OWNER, "So why pears?")
    assert learned.curiosity() == {OWNER: ["Why apples?"]}


@pytest.mark.parametrize("state", ["{broken", "[]", '{"owner": 3}', '{"owner": {"Why apples?": {"last": "x", "since": 5}}}'])
def test_damaged_offers_do_no_harm(tmp_path: Path, state: str) -> None:
    (tmp_path / "curiosity_offers.json").write_text(state, encoding="utf-8")
    learned = Learned(tmp_path)
    learned.write_curiosity({OWNER: ["Why apples?", "Why pears?"]})
    assert learned.next_question(OWNER) == "Why apples?"
    learned.answered(OWNER, "Fine.")
    learned.expire_questions(NIGHT.date())
    assert learned.next_question(OWNER) == "Why pears?"


async def test_a_new_question_finds_room_and_an_old_one_expires(world: World) -> None:
    world.learned.write_curiosity({OWNER: [f"Q{n}?" for n in range(MAX_QUESTIONS)]})
    world.learned.next_question(OWNER)
    world.learned.answered(OWNER, "Fine.")
    world.learned.next_question(OWNER)
    world.learned.answered(OWNER, "Fine.")
    world.memory.add_fact("Has a cat")
    await world.consolidate(curiosity=[{"speaker_id": OWNER, "question": question} for question in ("New?", "Newer?")])
    assert world.learned.curiosity() == {OWNER: ["Q2?", "Q3?", "Q4?", "New?", "Newer?"]}
    world.learned.expire_questions((NIGHT + QUESTION_MAX_DAYS * DAY).date())
    assert len(world.learned.curiosity()[OWNER]) == MAX_QUESTIONS
    world.learned.expire_questions((NIGHT + (QUESTION_MAX_DAYS + 1) * DAY).date())
    assert world.learned.curiosity() == {}


# ------------------------------------------------------- the passes themselves


async def test_the_newer_fact_wins_if_a_pair_is_under_both(world: World) -> None:
    old, new = world.memory.add_fact("Lives in Rome"), world.memory.add_fact("Lives in Rome again")
    await world.consolidate(merges=[{"keep": old, "drop": new}], supersedes=[{"old": old, "new": new, "reason": "x"}])
    rows = world.memory.connection.execute("SELECT id, superseded_by FROM memory_entries").fetchall()
    assert rows == [(old, str(new)), (new, None)]


def test_impressions_do_not_crowd_out_the_facts(world: World) -> None:
    for number in range(60):
        world.memory.add_fact(f"Fact {number} " + "x" * 80)
    for number in range(90):
        world.memory.add_fact(f"{IMPRESSION}guess {number} " + "x" * 80)
    sent = build_input(world.memory.connection, world.learned, NIGHT).facts
    guesses = [text for text in sent.values() if text.startswith(IMPRESSION)]
    assert guesses and sum(map(len, guesses)) <= FACTS_MAX_CHARS / 3 and len(sent) - len(guesses) >= 50


async def test_it_does_not_reflect_in_the_middle_of_a_conversation(world: World) -> None:
    world.say(*(f"m{n}" for n in range(10)), at=NIGHT - 10 * MINUTE)
    await world.reflection.tick(NIGHT)
    assert world.model.texts == []
    await world.reflection.tick(NIGHT + 20 * MINUTE)
    assert len(world.model.texts) == 1


# ---------------------------------------------------------------- failures


def test_what_counts_as_offline() -> None:
    assert is_offline(_offline()) and is_offline(ConnectionResetError())
    assert not is_offline(GeminiError("503")) and not is_offline(TimeoutError()) and not is_offline(PermissionError())


def test_how_long_it_waits() -> None:
    backoff, now, pauses = Backoff(), NIGHT, []
    for error in (*[_offline()] * (OFFLINE_TRIES + 1), *[GeminiError("503")] * 5):
        backoff.failed(error, now)
        assert backoff.waiting(now) and not backoff.waiting(now - HOUR)  # the clock was wrong
        pauses.append(backoff.retry_at - now)
        now = backoff.retry_at
        assert not backoff.waiting(now)
    assert pauses == [5 * MINUTE] * OFFLINE_TRIES + [HOUR, HOUR, 2 * HOUR, 4 * HOUR, 8 * HOUR, 8 * HOUR]
    assert Backoff.load(backoff.state()).retry_at == backoff.retry_at
    assert Backoff.load({"failed_at": NIGHT.isoformat()}).retry_at == NIGHT + HOUR  # a file from before
    backoff.succeeded()
    assert backoff.state() == {"failed_at": None} and not backoff.waiting(now)


@pytest.mark.parametrize("name", ["consolidation", "reflection"])
async def test_without_a_network_it_tries_again_soon(world: World, name: str) -> None:
    world.memory.add_fact("Has a cat")
    world.say(*(f"m{n}" for n in range(10)))
    world.model.fail = lambda _text: _offline()
    await getattr(world, name).tick(NIGHT)
    world.restart()
    world.model.fail = lambda _text: None
    await getattr(world, name).tick(NIGHT + 4 * MINUTE)
    assert len(world.model.texts) == 1
    await getattr(world, name).tick(NIGHT + 5 * MINUTE)
    assert len(world.model.texts) == 2


async def _until_done(world: World, requests: int = 40) -> list[dict[str, Any]]:
    now = NIGHT
    while world.learned.waiting_reflection() and len(world.model.texts) < requests:
        await world.reflection.tick(now)
        world.restart()  # it is all in the state file
        now += 10 * MINUTE
    path = world.memory.logs_dir / "reflection.log"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("forgotten", [False, True])
async def test_if_the_filters_refuse_what_she_knows_no_exchange_is_lost(world: World, forgotten: bool) -> None:
    fact = world.memory.add_fact("BAD")
    if forgotten:
        world.forget(fact)
    world.say(*(f"m{n}" for n in range(16)))
    world.model.fail = lambda text: GeminiBlockedError("no") if "BAD" in text else None
    world.model.answer = {"insights": [{"insight": "The user is BAD", "exchanges": [1, 2], "facts": [], "replaces": None}]}
    log = await _until_done(world)
    assert sum(entry.get("skipped", 0) for entry in log) == 0 and sum(entry["exchanges"] for entry in log if entry["ok"]) == 16
    assert world.memory.connection.execute("SELECT COUNT(*) FROM memory_entries").fetchone() == (1,)


async def test_if_the_filters_refuse_everything_nothing_is_lost_and_it_waits_longer(world: World) -> None:
    texts = [f"m{n}" for n in range(16)]
    world.say(*texts)
    world.model.fail = lambda _text: GeminiBlockedError("no")
    log = await _until_done(world, 14)
    assert sorted(turn["user"] for turn in world.learned.waiting_reflection()) == sorted(texts)
    last, before = (datetime.fromisoformat(entry["ts"]) for entry in (log[-1], log[-2]))
    assert last - before == 8 * HOUR and not any(entry.get("skipped") for entry in log)


async def test_the_very_first_exchange_can_be_the_bad_one(world: World) -> None:
    world.say("BAD", *(f"m{n}" for n in range(12)))
    world.model.fail = lambda text: GeminiBlockedError("no") if "BAD" in text else None
    log = await _until_done(world)
    assert world.learned.waiting_reflection() == []
    assert sum(entry.get("skipped", 0) for entry in log) == 1 and sum(entry["exchanges"] for entry in log if entry["ok"]) == 12


@pytest.mark.parametrize("before", [None, NIGHT - DAY])
async def test_a_late_hour_and_a_chat_past_midnight(world: World, before: datetime | None) -> None:
    late = NIGHT.replace(hour=23, minute=0)
    for name in ("reflection", "consolidation"):
        feature = getattr(world, name)
        getattr(feature.ctx.config, name).hour_local = 23
        feature._last_run = before  # noqa: SLF001
    world.say(*(f"m{n}" for n in range(10)), at=late - HOUR)
    world.say("still here", at=late + 80 * MINUTE)
    await world.reflection.tick(late + 90 * MINUTE)
    assert world.model.texts == []
    await world.reflection.tick(late + 2 * HOUR)
    assert len(world.model.texts) == 1
    await world.reflection.tick(late + 6 * HOUR)
    assert len(world.model.texts) == 1
    if before is not None:
        world.memory.add_fact("Has a cat")
        await world.consolidate(late + 2 * HOUR)
        assert len(world.model.texts) == 2


@pytest.mark.parametrize("line", [
    "\ufeff- [you said] Do not shout.", "* [you said] Do not shout.", "1. [you said] Do not shout.", "-[you said] Do not shout.",
    "- [you said]: Do not shout.", "\ufeff[You said:]Do not shout.", "2)[you said] Do not shout.",
])
def test_the_mark_is_found_however_the_line_was_typed(tmp_path: Path, line: str) -> None:
    path = tmp_path / "reflections" / "lessons.md"
    path.parent.mkdir()
    path.write_text(f"{line}\n* Do use puns.\n", encoding="utf-8")
    learned = Learned(tmp_path)
    assert learned.corrections() == ["Do not shout."] and learned.lessons() == ["Do not shout.", "Do use puns."]


async def test_one_exchange_that_the_filters_refuse_does_not_block_the_rest(world: World) -> None:
    world.say(*("BAD" if n == 5 else f"m{n}" for n in range(16)))
    world.model.fail = lambda text: GeminiBlockedError("no") if "BAD" in text else None
    now = NIGHT
    while world.learned.waiting_reflection() and len(world.model.texts) < 40:
        await world.reflection.tick(now)
        world.restart()  # it is all in the state file
        now += 10 * MINUTE
    assert world.learned.waiting_reflection() == [] and len(world.model.texts) <= 15
    log = [json.loads(line) for line in (world.memory.logs_dir / "reflection.log").read_text(encoding="utf-8").splitlines()]
    assert sum(entry.get("skipped", 0) for entry in log) == 1 and sum(entry["exchanges"] for entry in log if entry["ok"]) == 15
    assert [entry["exchanges"] for entry in log[:MAX_BLOCKED + 1]] == [16] * MAX_BLOCKED + [8]
    assert "blocked" not in json.loads((world.memory.memory_dir / "reflection.json").read_text(encoding="utf-8"))
