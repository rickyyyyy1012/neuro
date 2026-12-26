"""The parts of self-learning that live in the memory store, ``core/learned.py`` and the brain's prompt. Offline."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from typing import Any

import pytest

from core import memory as memory_module
from core.brain import CompanionBrain
from core.config import AppConfig
from core.features.persona_notes import add_note
from core.history import ChatHistory
from core.learned import Learned, is_asked, valid_speaker
from core.memory import LEARNING_COLUMNS, MemoryStore, relevance, third_person

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
ENTRIES = "SELECT id, ts, role, kind, content, speaker_id FROM memory_entries"


def _embed(text: str) -> list[float]:
    """The closer to 'cats', the higher the first number."""
    return [1.0, 0.0] if text.startswith("cats") else [0.8, 0.6] if text.startswith("dogs") else [0.0, 1.0]


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(MemoryStore, "_now", lambda _self: NOW)
    memory = MemoryStore(AppConfig(), embedder=_embed, embedding_dim=2, base_dir=tmp_path)
    yield memory
    memory.close()


def _set(store: MemoryStore, entry_id: int, **values: Any) -> None:
    assert store.connection is not None
    for name, value in values.items():
        store.connection.execute(f"UPDATE memory_entries SET {name} = ? WHERE id = ?", (value, entry_id))
    store.connection.commit()


def _get(store: MemoryStore, entry_id: int, name: str) -> Any:
    assert store.connection is not None
    return store.connection.execute(f"SELECT {name} FROM memory_entries WHERE id = ?", (entry_id,)).fetchone()[0]


# --------------------------------------------------------------- migration


def _database_from_before(tmp_path: Path) -> list[tuple[Any, ...]]:
    memory = MemoryStore(AppConfig(), embedder=_embed, embedding_dim=2, base_dir=tmp_path)
    memory.add_fact("cats are fine")
    memory.add_fact("dogs are fine", "42")
    memory.add_turn("user", "hello")
    assert memory.connection is not None
    for column in LEARNING_COLUMNS:
        memory.connection.execute(f"ALTER TABLE memory_entries DROP COLUMN {column}")
    memory.connection.execute("DROP TABLE relations")
    memory.connection.commit()
    rows = memory.connection.execute(ENTRIES).fetchall()
    memory.close()
    return rows


def test_the_upgrade_keeps_every_row_and_happens_once(tmp_path: Path) -> None:
    rows = _database_from_before(tmp_path)
    backup = tmp_path / "memory" / "vectors.db.pre-consolidation.bak"
    assert not backup.exists()
    memory = MemoryStore(AppConfig(), embedder=_embed, embedding_dim=2, base_dir=tmp_path)
    assert memory.connection is not None
    assert memory.connection.execute(ENTRIES).fetchall() == rows and memory.vector_count() == 3
    defaults = memory.connection.execute(f"SELECT {', '.join(LEARNING_COLUMNS)} FROM memory_entries").fetchall()
    assert defaults == [(1.5, None, 0, None, None, None, None, None)] * 3
    assert memory.connection.execute("SELECT count(*) FROM relations").fetchone() == (0,)
    memory.close()
    with closing(sqlite3.connect(backup)) as old:
        assert old.execute("SELECT * FROM memory_entries").fetchall() == rows
    backup.unlink()
    MemoryStore(AppConfig(), embedder=_embed, embedding_dim=2, base_dir=tmp_path).close()
    assert not backup.exists()


def test_a_failed_upgrade_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = _database_from_before(tmp_path)
    counts = iter([3, 3, 2])  # for the backup decision, before, after
    monkeypatch.setattr(memory_module, "_entry_count", lambda _conn: next(counts))
    with pytest.raises(RuntimeError, match="3 entries before, 2 after"):
        MemoryStore(AppConfig(), embedder=_embed, embedding_dim=2, base_dir=tmp_path)
    with closing(sqlite3.connect(tmp_path / "memory" / "vectors.db")) as conn:
        assert conn.execute("SELECT * FROM memory_entries").fetchall() == rows
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'relations'").fetchone() is None


# ----------------------------------------------------------------- ranking


def test_relevance() -> None:
    today, long_ago = NOW.isoformat(), (NOW - timedelta(days=365)).isoformat()
    assert relevance(0.5, 2.0, today, NOW) == pytest.approx(0.54)
    assert relevance(0.5, None, today, NOW) == relevance(0.5, 1.5, today, NOW)
    assert relevance(0.5, 2.0, long_ago, NOW) < relevance(0.5, 2.0, today, NOW) < relevance(0.5, 5.0, today, NOW)
    assert relevance(0.5, 1.0, long_ago, NOW) > relevance(0.42, 5.0, today, NOW)  # what is clearly more similar wins
    assert relevance(0.5, 2.0, (NOW + timedelta(days=3)).isoformat(), NOW) == pytest.approx(0.54)  # the clock was wrong
    assert relevance(0.5, 2.0, "rubbish", NOW) == pytest.approx(0.54)


def test_an_old_fact_is_found_although_many_newer_ones_matter_more(store: MemoryStore) -> None:
    old = store.add_fact("cats make the user sneeze")
    _set(store, old, ts=(NOW - timedelta(days=200)).isoformat(), importance=1.0)
    for number in range(20):
        _set(store, store.add_fact(f"dogs {number}"), importance=5.0, last_retrieved=NOW.isoformat())
    assert store.retrieve("cats?", 3)[0]["id"] == old


def test_importance_and_then_age_decide_between_equals(store: MemoryStore) -> None:
    old, new = store.add_fact("cats one"), store.add_fact("cats two")
    _set(store, old, ts=(NOW - timedelta(days=60)).isoformat())
    assert [item["id"] for item in store.retrieve("cats?")] == [new, old]
    _set(store, old, importance=4.0)
    assert [item["id"] for item in store.retrieve("cats?")] == [old, new]


def test_what_was_said_before_finds_facts_too_but_the_query_counts_more(store: MemoryStore) -> None:
    cats, other = store.add_fact("cats"), store.add_fact("something else")
    assert [item["id"] for item in store.retrieve("what now")] == [other]
    assert [item["id"] for item in store.retrieve("what now", context=["cats?", " "])] == [other, cats]
    assert [item["id"] for item in store.retrieve("what now", 1, context=["cats?"])] == [other]
    assert store.retrieve("cats?", speaker_id="42", context=["cats?"]) == []


def test_superseded_entries_are_not_found(store: MemoryStore) -> None:
    old, new = store.add_fact("cats old"), store.add_fact("cats new")
    _set(store, old, superseded_by=str(new))
    assert [item["id"] for item in store.retrieve("cats?")] == [new]
    assert not store.has_fact("cats old") and store.has_fact("cats new")


def test_what_was_used_is_noted(store: MemoryStore) -> None:
    cats, other = store.add_fact("cats"), store.add_fact("else")
    store.retrieve("cats?", 1)
    store.get_context("cats?")
    assert _get(store, cats, "retrieve_count") == 2 and _get(store, cats, "last_retrieved") == NOW.isoformat()
    assert _get(store, other, "retrieve_count") == 0  # nothing like the query: not found, so not kept fresh


def _found(store: MemoryStore, query: str = "cats?", top_k: int = 5) -> list[str]:
    return [item["content"] for item in store.retrieve(query, top_k)]


def _link(store: MemoryStore, src: int, dst: int) -> None:
    assert store.connection is not None
    store.connection.execute("INSERT INTO relations VALUES (?, ?, 'because of', '')", (str(src), str(dst)))
    store.connection.commit()


def test_nothing_is_found_when_nothing_is_similar(store: MemoryStore) -> None:
    store.add_fact("something else")
    store.add_turn("user", "something else that is long enough", recent=False)
    assert _found(store) == []


def test_messages_only_fill_the_places_that_facts_leave(store: MemoryStore) -> None:
    turn = "cats are what I talked about"
    store.add_turn("user", turn, recent=False)
    store.add_fact("dogs one")
    store.add_fact("dogs two")
    found = _found(store)
    assert set(found[:2]) == {"dogs one", "dogs two"} and found[2:] == [turn]  # although it is the closest
    assert set(_found(store, top_k=2)) == {"dogs one", "dogs two"}


def test_commands_their_answers_and_very_short_messages_are_not_found(store: MemoryStore) -> None:
    for role, text in (
        ("user", "/search cats and their habits"), ("assistant", "cats sleep for most of the day"),
        ("user", "cats"), ("assistant", "cats are not a command's answer"),
    ):
        store.add_turn(role, text, recent=False)
    store.connection.execute("UPDATE memory_vectors SET embedding = '[1.0, 0.0]'")  # all of them match perfectly
    assert _found(store) == ["cats are not a command's answer"]


def test_linked_facts_come_along(store: MemoryStore) -> None:
    cats, why, more, third = (store.add_fact(text) for text in ("cats", "why", "more", "third"))
    old, forgotten = store.add_fact("old"), store.add_fact("forgotten")
    stranger = store.add_fact("a guest's", "42")
    _set(store, old, superseded_by=str(why))
    _set(store, forgotten, superseded_by="manual")
    for other in (forgotten, stranger, old):
        _link(store, cats, other)
    assert [item["content"] for item in store.retrieve("cats?", 5, "owner")] == ["cats", "why"]
    assert _get(store, why, "retrieve_count") == 1
    _link(store, more, cats)  # in either direction
    _link(store, cats, third)
    assert len(store.retrieve("cats?", 5, "owner")) == 1 + memory_module.MAX_LINKED
    assert [item["content"] for item in store.retrieve("cats?", 1, "owner")] == ["cats"]


def test_a_question_about_oneself_is_also_asked_in_the_third_person(tmp_path: Path) -> None:
    assert third_person("What am I doing with my cat? I'm lost, tell me") == (
        "What the user is doing with the user's cat? the user is lost, tell the user"
    )
    assert third_person("mimic the army") == "mimic the army"
    memory = MemoryStore(AppConfig(), embedder=lambda t: [1.0, 0.0] if "the user" in t else [0.0, 1.0], embedding_dim=2,
                         base_dir=tmp_path)
    memory.add_fact("the user has a cat")
    assert _found(memory, "what do I have?") == ["the user has a cat"] and _found(memory, "lol") == []
    memory.close()


# ------------------------------------------------------------------- files


def test_speaker_ids_are_checked_before_they_become_file_names(tmp_path: Path) -> None:
    learned = Learned(tmp_path)
    for bad in ("../x", "", "a", "1/2", "1" * 21, "owner\n"):
        assert not valid_speaker(bad) and learned.relationship(bad) == "" and learned.summary(bad) == ""
        with pytest.raises(ValueError):
            learned.log_turn(bad, "hi", "yo")
    assert not list(tmp_path.iterdir())


def test_the_files_are_kept_short(tmp_path: Path) -> None:
    learned = Learned(tmp_path)
    learned.write_notes(["- one\ntwo", "", *(f"n{i}" for i in range(40))])
    assert learned.notes().splitlines()[0] == "- one two" and len(learned.notes().splitlines()) == 20
    learned.write_relationship("42", "word " * 300)
    assert len(learned.relationship("42").split()) == 120
    learned.write_curiosity({"42": ["a?"] * 9, "../x": ["b?"], "owner": [" "]})
    assert learned.curiosity() == {"42": ["a?"] * 5}


def test_what_was_said_during_the_summary_is_kept(tmp_path: Path) -> None:
    learned = Learned(tmp_path)
    for number in range(3):
        learned.log_turn("42", f"m{number}", "ok")
    assert learned.waiting_speakers() == ["42"] and len(learned.waiting_turns("42")) == 3
    learned.write_summary("42", "They said things.", 2)
    assert learned.summary("42") == "They said things." and [t["user"] for t in learned.waiting_turns("42")] == ["m2"]
    learned.write_summary("42", "More.", 1)
    assert learned.waiting_speakers() == []


def test_is_asked() -> None:
    question = "How did the guitar lesson go?"
    assert is_asked(question, "So, how was that guitar lesson?")
    assert not is_asked(question, "The guitar lesson. Right.")
    assert not is_asked(question, "Why is the sky blue?")


# --------------------------------------------------------------- the prompt


class Model:
    def __init__(self) -> None:
        self.systems: list[str] = []
        self.reply = "Fine."

    async def generate_json(self, system: str, _contents: Any, _schema: Any, image: Any = None, **_kw: Any) -> Any:
        self.systems.append(system)
        return {"reply": self.reply, "mood_delta": {}, "new_memory": None, "react": None}


GUEST = {"id": "42", "name": "Alice", "is_owner": False}


@pytest.fixture
def world(store: MemoryStore, tmp_path: Path) -> tuple[CompanionBrain, Model, Learned]:
    model = Model()
    brain = CompanionBrain(AppConfig(), model, ChatHistory(tmp_path / "history"), store,
                           mood_path=tmp_path / "mood.json", schema=object())
    store.learned.write_notes(["Keep it short."])
    store.learned.write_relationship("owner", "Old friends.")
    store.learned.write_relationship("42", "She likes puns.")
    store.learned.write_curiosity({"owner": ["How did the guitar lesson go?"], "42": ["Which pun was best?"]})
    store.summary_path.write_text("The owner's secret.", encoding="utf-8")
    store.learned.write_curiosity(store.learned.curiosity())
    return brain, model, store.learned


async def test_everyone_gets_the_notes_and_only_their_own_rest(world: Any) -> None:
    brain, model, learned = world
    learned.log_turn("42", "x", "y")
    learned.write_summary("42", "Alice has a cat.", 1)
    await brain.companion_turn("hi")
    await brain.companion_turn("hi", input_source="discord", speaker=GUEST)
    owner, guest = model.systems
    assert "Keep it short." in owner and "Keep it short." in guest
    for text in ("Old friends.", "guitar lesson", "The owner's secret."):
        assert text in owner and text not in guest
    for text in ("She likes puns.", "Which pun was best?", "Alice has a cat."):
        assert text in guest and text not in owner
    assert owner.count("You've been curious about:") == 1


async def test_a_question_is_forgotten_once_asked(world: Any) -> None:
    brain, model, learned = world
    await brain.companion_turn("hi")
    assert learned.next_question("owner")
    model.reply = "How did your guitar lesson go?"
    await brain.companion_turn("hi")
    assert not learned.next_question("owner") and learned.next_question("42")


async def test_proactive_and_roleplay_turns(world: Any) -> None:
    brain, model, learned = world
    await brain.proactive_turn("say something")
    assert "Old friends." in model.systems[0] and "curious about" not in model.systems[0]
    chat_id = brain.history.create_roleplay_chat("Space", "On a ship.")
    await brain.companion_turn("hi", chat_id=chat_id, input_source="discord", speaker=GUEST)
    assert "Keep it short." not in model.systems[1] and "She likes puns." not in model.systems[1]
    assert learned.waiting_speakers() == []


async def test_everyones_turns_wait_for_a_summary_of_their_own(world: Any) -> None:
    brain, _model, learned = world
    await brain.companion_turn("mine")
    await brain.companion_turn("hers", input_source="discord", speaker=GUEST)
    assert learned.waiting_speakers() == ["42", "owner"] and learned.waiting_turns("owner")[0]["user"] == "mine"
    (turn,) = learned.waiting_turns("42")
    assert (turn["user"], turn["neuro"]) == ("hers", "Fine.") and turn["ts"]
    brain.config.memory.summaries.enabled = False
    await brain.companion_turn("again", input_source="discord", speaker=GUEST)
    assert len(learned.waiting_turns("42")) == 1


def test_odd_line_breaks_are_still_one_exchange(tmp_path: Path) -> None:
    learned = Learned(tmp_path)
    text = "a\u2028b\u2029c\x85d\ne"
    learned.log_turn("42", text, "ok")
    learned.log_turn("42", "next", "ok")
    assert [turn["user"] for turn in learned.waiting_turns("42")] == [text, "next"]
    learned.write_summary("42", "Sum.", 1)
    assert [turn["user"] for turn in learned.waiting_turns("42")] == ["next"]


def test_a_failed_embedding_leaves_no_entry(tmp_path: Path) -> None:
    def embed(text: str) -> list[float]:
        if text == "bad":
            raise RuntimeError("no model")
        return [1.0, 0.0]

    memory = MemoryStore(AppConfig(), embedder=embed, embedding_dim=2, base_dir=tmp_path)
    with pytest.raises(RuntimeError):
        memory.add_fact("bad")
    memory.add_fact("good")
    assert not memory.has_fact("bad") and memory.vector_count() == 1
    memory.close()


async def test_the_owners_instructions_are_for_the_owners_turns_only(world: Any) -> None:
    brain, model, learned = world
    add_note(learned.dir, "No puns before noon.")
    roleplay = brain.history.create_roleplay_chat("Space", "On a ship.")
    await brain.companion_turn("hi")
    await brain.companion_turn("hi", input_source="discord", speaker=GUEST)
    await brain.companion_turn("hi", chat_id=roleplay)
    owner, guest, scene = model.systems
    assert owner.index("[Notes to self]") < owner.index("[Instructions from your owner]") < owner.index("- No puns")
    assert "No puns" not in guest + scene and "[Instructions from your owner]" not in guest + scene
