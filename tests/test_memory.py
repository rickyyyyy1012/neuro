"""Offline unit tests for core.memory (mocked embedder, real sqlite-vec)."""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3

import pytest

from core import memory as memory_module
from core.config import AppConfig, MemorySection, ModelSection
from core.memory import MemoryBudgetExceeded, MemoryStore


def _mock_embedder(text: str) -> list[float]:
    """Deterministic 4-dim embedding for offline cosine similarity tests."""
    lower = text.lower()
    if "coffee" in lower or "espresso" in lower:
        return [1.0, 0.0, 0.0, 0.0]
    if "python" in lower or "code" in lower:
        return [0.0, 1.0, 0.0, 0.0]
    if "name" in lower or "ricardo" in lower:
        return [0.0, 0.0, 1.0, 0.0]
    return [0.0, 0.0, 0.0, 1.0]


def _make_config(max_prompt_tokens: int = 15000, recent_buffer_size: int = 20) -> AppConfig:
    return AppConfig(
        model=ModelSection(
            default="gemini-3.5-flash-lite",
            fallback="gemini-3.1-flash-lite",
            max_prompt_tokens=max_prompt_tokens,
        ),
        memory=MemorySection(
            enabled=True,
            recent_buffer_size=recent_buffer_size,
            summarize_every_n_turns=15,
            retrieval_top_k=5,
            embedding_model="all-MiniLM-L6-v2",
        ),
    )


def test_add_turn_persists_recent_and_grows_vectors(tmp_path: Path) -> None:
    store = MemoryStore(
        _make_config(),
        embedder=_mock_embedder,
        embedding_dim=4,
        base_dir=tmp_path,
    )
    try:
        store.add_turn("user", "I love espresso coffee.")
        store.add_turn("assistant", "Espresso is great!")

        assert store.turn_count() == 2
        assert store.vector_count() == 2

        lines = store.recent_path.read_text(encoding="utf-8").strip().splitlines()
        assert len(lines) == 2
        first = json.loads(lines[0])
        assert first["role"] == "user"
        assert "espresso" in first["content"]
    finally:
        store.close()


def test_get_context_assembles_blocks_in_order_and_logs_budget(tmp_path: Path) -> None:
    store = MemoryStore(
        _make_config(),
        embedder=_mock_embedder,
        embedding_dim=4,
        base_dir=tmp_path,
    )
    try:
        store.summary_path.write_text("User likes terminal tools.", encoding="utf-8")
        store.add_fact("User's name is Ricardo.")
        store.add_turn("user", "I write Python code.")
        store.add_turn("assistant", "Nice!")

        ctx = store.get_context("What is my name?", system_prompt="Be concise.")

        assert ctx.system_extra == "User likes terminal tools."
        assert ctx.context_turns[0]["content"].startswith("[Retrieved Memory]")
        assert "Ricardo" in ctx.context_turns[0]["content"]
        assert ctx.context_turns[1] == {"role": "user", "content": "I write Python code."}
        assert ctx.context_turns[2] == {"role": "assistant", "content": "Nice!"}
        assert ctx.context_turns[3] == {"role": "user", "content": "What is my name?"}
        assert all("[Memory Summary]" not in turn["content"] for turn in ctx.context_turns)

        for key in ("system", "summary", "retrieved", "recent", "query", "total"):
            assert key in ctx.layer_tokens
            assert ctx.layer_tokens[key] >= 0
        assert store.budget_log_path.exists()
    finally:
        store.close()


def test_retrieve_excludes_turns_in_recent_buffer(tmp_path: Path) -> None:
    store = MemoryStore(
        _make_config(recent_buffer_size=5),
        embedder=_mock_embedder,
        embedding_dim=4,
        base_dir=tmp_path,
    )
    try:
        store.add_turn("user", "I drink espresso every morning.")
        results = store.retrieve("coffee preference")
        assert results == []
    finally:
        store.close()


def test_get_context_budget_guard_raises(tmp_path: Path) -> None:
    store = MemoryStore(
        _make_config(max_prompt_tokens=20),
        embedder=_mock_embedder,
        embedding_dim=4,
        base_dir=tmp_path,
    )
    try:
        store.add_turn("user", "a" * 200)
        with pytest.raises(MemoryBudgetExceeded):
            store.get_context("short query", system_prompt="sys")
    finally:
        store.close()


# ---------------------------------------------------------------- speakers


def _store(tmp_path: Path, **config: int) -> MemoryStore:
    return MemoryStore(_make_config(**config), embedder=_mock_embedder, embedding_dim=4, base_dir=tmp_path)


def test_facts_belong_to_one_speaker(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        store.add_fact("The user drinks coffee.")
        assert store.has_fact("The user drinks coffee.") and not store.has_fact("The user drinks coffee.", "987")
        store.add_fact("The user drinks coffee.", "987")  # the same words about someone else
        store.add_fact("The user hates espresso.", "987")

        def found(speaker_id: str | None) -> list[str]:
            return sorted(item["content"] for item in store.retrieve("coffee?", 5, speaker_id=speaker_id))

        assert found("owner") == ["The user drinks coffee."]
        assert found("987") == ["The user drinks coffee.", "The user hates espresso."]
        assert found("555") == [] and len(found(None)) == 3
    finally:
        store.close()


def test_other_speakers_closer_facts_do_not_crowd_out_the_result(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        for number in range(8):
            store.add_fact(f"Coffee fact {number}.")
        store.add_fact("Alice has a cat.", "987")  # far from the query, but all there is about Alice
        assert [item["content"] for item in store.retrieve("coffee?", 2, speaker_id="987")] == ["Alice has a cat."]
    finally:
        store.close()


def test_a_guests_context_has_nothing_of_the_owners(tmp_path: Path) -> None:
    store = _store(tmp_path)
    try:
        store.summary_path.write_text("The owner likes terminal tools.", encoding="utf-8")
        store.add_turn("user", "I write Python code.")
        store.add_fact("The user drinks coffee.")
        store.add_fact("The user drinks espresso.", "987")
        guest = store.get_context("coffee?", speaker_id="987")
        assert guest.system_extra == "" and [item["content"] for item in guest.retrieved] == ["The user drinks espresso."]
        assert len(guest.context_turns) == 2  # what was retrieved, and the query
        owner = store.get_context("coffee?")
        assert owner.system_extra and [item["content"] for item in owner.retrieved] == ["The user drinks coffee."]
    finally:
        store.close()


def _old_database(tmp_path: Path) -> list[tuple[object, ...]]:
    """vectors.db as it was before ``speaker_id``; returns its rows."""
    store = _store(tmp_path)
    store.add_turn("user", "I love espresso.")
    store.add_fact("The user's name is Ricardo.")
    store.add_fact("The user writes Python.")
    assert store._conn is not None  # noqa: SLF001
    for column in ("speaker_id", *memory_module.LEARNING_COLUMNS):
        store._conn.execute(f"ALTER TABLE memory_entries DROP COLUMN {column}")  # noqa: SLF001
    store._conn.execute("DROP TABLE relations")  # noqa: SLF001
    store._conn.commit()  # noqa: SLF001
    rows = store._conn.execute("SELECT * FROM memory_entries").fetchall()  # noqa: SLF001
    store.close()
    (tmp_path / "memory" / "vectors.db.bak").unlink(missing_ok=True)
    return rows


def test_an_old_database_is_upgraded_once_without_losing_rows(tmp_path: Path) -> None:
    rows = _old_database(tmp_path)
    assert len(rows) == 3 and len(rows[0]) == 5
    backup = tmp_path / "memory" / "vectors.db.bak"

    store = _store(tmp_path)
    assert store._conn is not None  # noqa: SLF001
    upgraded = store._conn.execute("SELECT id, ts, role, kind, content, speaker_id FROM memory_entries").fetchall()  # noqa: SLF001
    assert upgraded == [(*row, "owner") for row in rows] and store.vector_count() == 3
    assert store.retrieve("name?", 1, speaker_id="owner")[0]["content"] == "The user's name is Ricardo."
    assert store.retrieve("name?", 1, speaker_id="987") == []
    store.close()
    with closing(sqlite3.connect(backup)) as old:
        assert old.execute("SELECT * FROM memory_entries").fetchall() == rows

    backup.unlink()
    _store(tmp_path).close()
    assert not backup.exists()  # nothing left to upgrade


def test_a_failed_upgrade_leaves_the_database_as_it_was(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = _old_database(tmp_path)
    counts = iter([3, 99])  # for the backup decision, then "before"
    monkeypatch.setattr(memory_module, "_entry_count", lambda _conn: next(counts))
    with pytest.raises(RuntimeError, match="99 entries before, 3 after"):
        _store(tmp_path)
    with closing(sqlite3.connect(tmp_path / "memory" / "vectors.db")) as conn:
        assert conn.execute("SELECT * FROM memory_entries").fetchall() == rows  # no speaker_id column


def test_a_new_database_needs_no_backup(tmp_path: Path) -> None:
    _store(tmp_path).close()
    assert not (tmp_path / "memory" / "vectors.db.bak").exists()
