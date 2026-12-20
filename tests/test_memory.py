"""Offline unit tests for core.memory (mocked embedder, real sqlite-vec)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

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
