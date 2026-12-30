"""core/files.py: a file that is in use for a moment is neither missing nor empty."""

from __future__ import annotations

from pathlib import Path

import pytest

from core import files


@pytest.fixture(autouse=True)
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []
    monkeypatch.setattr(files.time, "sleep", slept.append)
    return slept


def _in_use(monkeypatch: pytest.MonkeyPatch, owner: object, name: str, times: int) -> None:
    left, real = [times], getattr(owner, name)

    def call(*args: object, **kwargs: object) -> object:
        if left[0]:
            left[0] -= 1
            raise PermissionError(13, "in use")
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, call)


def test_a_file_in_use_is_read_as_soon_as_it_is_free(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, waits: list[float]) -> None:
    (tmp_path / "a.txt").write_text("all of it", encoding="utf-8")
    _in_use(monkeypatch, Path, "read_text", len(files.IN_USE_WAITS_S))
    assert files.read_if_there(tmp_path / "a.txt") == "all of it"
    assert waits == list(files.IN_USE_WAITS_S)


def test_a_file_that_stays_in_use_is_not_a_missing_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "a.txt").write_text("all of it", encoding="utf-8")
    _in_use(monkeypatch, Path, "read_text", len(files.IN_USE_WAITS_S) + 1)
    with pytest.raises(PermissionError):
        files.read_if_there(tmp_path / "a.txt")


def test_a_missing_file_is_none_at_once(tmp_path: Path, waits: list[float]) -> None:
    assert files.read_if_there(tmp_path / "a.txt") is None
    assert waits == []


def test_a_file_is_replaced_as_soon_as_it_is_free(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "new folder" / "a.txt"
    files.replace_text(path, "old")
    _in_use(monkeypatch, files.os, "replace", 2)
    files.replace_text(path, "new")
    assert path.read_text(encoding="utf-8") == "new"
    assert [p.name for p in path.parent.iterdir()] == ["a.txt"]


def test_the_waits_do_not_hold_up_the_event_loop() -> None:
    assert sum(files.IN_USE_WAITS_S) < 0.2
