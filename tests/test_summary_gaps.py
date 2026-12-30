"""The terminal's rolling summary has to see every message once, however the interval and the buffer are set."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

import pytest

from core.config import AppConfig, MemorySection
from core.memory import MemoryStore


def _store(root: Path, every: int, buffer: int) -> MemoryStore:
    config = AppConfig(memory=MemorySection(recent_buffer_size=buffer, summarize_every_n_turns=every))
    return MemoryStore(config, embedder=lambda _text: [1.0, 0.0], embedding_dim=2, base_dir=root)


class Model:
    def __init__(self) -> None:
        self.seen: set[int] = set()
        self.calls = 0
        self.fails = False

    async def __call__(self, prompt: str) -> str:
        self.calls += 1
        if self.fails:
            raise RuntimeError("no connection")
        self.seen |= {int(number) for number in re.findall(r"msg(\d+)\b", prompt.split("Recent turns:")[1])}
        return "summary"


async def _talk(store: MemoryStore, model: Model, first: int, last: int) -> None:
    """Messages ``first`` to ``last``, in pairs: the summary is only tried after an answer."""
    for number in range(first, last, 2):
        store.add_turn("user", f"msg{number}")
        store.add_turn("assistant", f"msg{number + 1}")
        try:
            await store.maybe_summarize(model)
        except (RuntimeError, OSError):
            pass


@pytest.mark.parametrize(("every", "buffer", "calls"), [(15, 20, 8), (4, 20, 30), (15, 15, 8), (15, 10, 13), (100, 6, 24), (15, 2, 60)])
async def test_no_message_is_left_out(tmp_path: Path, every: int, buffer: int, calls: int) -> None:
    store, model = _store(tmp_path, every, buffer), Model()
    try:
        await _talk(store, model, 0, 120)
    finally:
        store.close()
    assert set(range(120 - max(every, 2))) <= model.seen and model.seen >= set(range(0, 120 - buffer))
    assert model.calls == calls


async def test_a_summary_that_failed_is_made_with_the_next_answer(tmp_path: Path) -> None:
    store, model = _store(tmp_path, 15, 20), Model()
    try:
        await _talk(store, model, 0, 14)
        model.fails = True
        await _talk(store, model, 14, 16)
        model.fails = False
        assert model.calls == 1 and not model.seen
        await _talk(store, model, 16, 18)
        assert model.seen == set(range(18))
    finally:
        store.close()


async def test_a_new_start_does_not_cost_a_summary_of_its_own(tmp_path: Path) -> None:
    model = Model()
    for start in range(0, 40, 10):  # four short evenings
        store = _store(tmp_path, 15, 20)
        try:
            await _talk(store, model, start, start + 10)
        finally:
            store.close()
    assert model.calls == 2 and set(range(30)) <= model.seen


async def test_never_stays_never(tmp_path: Path) -> None:
    store, model = _store(tmp_path, 0, 20), Model()
    try:
        await _talk(store, model, 0, 60)
    finally:
        store.close()
    assert model.calls == 0


async def test_a_summary_in_use_is_not_taken_for_an_empty_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, model = _store(tmp_path, 4, 20), Model()
    store.summary_path.write_text("all of last year\n", encoding="utf-8")
    read = Path.read_text

    def in_use(self: Path, *args: Any, **options: Any) -> str:
        if self == store.summary_path:
            raise PermissionError(13, "in use")
        return read(self, *args, **options)

    try:
        with monkeypatch.context() as patched:
            patched.setattr(Path, "read_text", in_use)
            await _talk(store, model, 0, 4)
        assert model.calls == 0 and store.read_summary() == "all of last year"
        await _talk(store, model, 4, 6)
        assert model.calls == 1 and store.read_summary() == "summary"
    finally:
        store.close()
