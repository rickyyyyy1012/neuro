"""Offline unit tests for rolling summarization in core.memory."""

from __future__ import annotations

from pathlib import Path

from core.config import AppConfig, MemorySection, ModelSection
from core.memory import MemoryStore


def _mock_embedder(text: str) -> list[float]:
    del text
    return [1.0, 0.0, 0.0, 0.0]


async def test_maybe_summarize_fires_at_configured_interval(tmp_path: Path) -> None:
    config = AppConfig(
        model=ModelSection(max_prompt_tokens=15000),
        memory=MemorySection(
            enabled=True,
            recent_buffer_size=20,
            summarize_every_n_turns=3,
            retrieval_top_k=5,
            embedding_model="all-MiniLM-L6-v2",
        ),
    )
    store = MemoryStore(config, embedder=_mock_embedder, embedding_dim=4, base_dir=tmp_path)
    calls: list[str] = []

    async def fake_llm(prompt: str) -> str:
        calls.append(prompt)
        return "- Updated summary line"

    try:
        store.add_turn("user", "turn 1")
        assert await store.maybe_summarize(fake_llm) is False
        assert calls == []

        store.add_turn("assistant", "turn 2")
        assert await store.maybe_summarize(fake_llm) is False
        assert calls == []

        store.add_turn("user", "turn 3")
        assert await store.maybe_summarize(fake_llm) is True
        assert len(calls) == 1
        assert store.read_summary() == "- Updated summary line"

        # Calling again at the same turn count does not re-summarize
        assert await store.maybe_summarize(fake_llm) is False
        assert len(calls) == 1
    finally:
        store.close()
