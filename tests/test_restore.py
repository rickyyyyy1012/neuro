"""Putting a backup back. Offline and inside ``tmp_path``: every call passes ``root``."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3

import pytest

from core import restore as restore_module
from core.backups import run_backup
from core.config import AppConfig
from core.process_control import BOT_LOCK_NAME
from core.restore import RestoreError, list_restorable, main, restore

NOW = datetime(2026, 12, 22, 20, 15, tzinfo=timezone.utc)
DAY, NAME = "2026-12-22", "2026-12-22-2015"
LATER = NOW + timedelta(days=1)
ASIDE = "before-restore-2026-12-23-201500"


def _remember(root: Path, *facts: str) -> None:
    with closing(sqlite3.connect(root / "memory" / "vectors.db")) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS memory_entries (id INTEGER PRIMARY KEY, content TEXT)")
        conn.executemany("INSERT INTO memory_entries (content) VALUES (?)", [(fact,) for fact in facts])
        conn.commit()


def _facts(db: Path) -> list[str]:
    with closing(sqlite3.connect(db)) as conn:
        return [row[0] for row in conn.execute("SELECT content FROM memory_entries ORDER BY id")]


def _write(root: Path, **files: str) -> None:
    for name, text in files.items():
        path = root / name.replace("__", "/").replace("_md", ".md").replace("_jsonl", ".jsonl").replace("_json", ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _state(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for folder in ("memory", "history") for p in (root / folder).rglob("*") if p.is_file()}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A backup of the old state, then a day in which everything changed."""
    (tmp_path / "config.toml").write_text("[backup]\nkeep = 14\n", encoding="utf-8")
    (tmp_path / "history").mkdir()
    (tmp_path / "memory").mkdir()
    _remember(tmp_path, "likes tea")
    _write(tmp_path, memory__summary_md="old", memory__diary__a_md="old day", history__one_jsonl="old chat\n")
    run_backup(now=NOW, root=tmp_path, config=AppConfig())
    _remember(tmp_path, "likes coffee")
    _write(tmp_path, memory__summary_md="new", memory__diary__b_md="new day", memory__mood_json="{}",
           history__one_jsonl="old chat\nmore\n", history__two_jsonl="new chat\n", history__last_json="{}")
    (tmp_path / "memory" / "personalities.toml").write_text("mine", encoding="utf-8")
    (tmp_path / "memory" / "vectors.db.bak").write_text("other", encoding="utf-8")
    return tmp_path


def test_restore_brings_the_old_state_back_and_keeps_the_new_one(root: Path) -> None:
    aside = restore(root / "backups" / DAY / NAME, root=root, now=LATER)
    memory, history = root / "memory", root / "history"
    assert _facts(memory / "vectors.db") == ["likes tea"]
    assert (memory / "summary.md").read_text(encoding="utf-8") == "old"
    assert [p.name for p in (memory / "diary").iterdir()] == ["a.md"] and not (memory / "mood.json").exists()
    assert (history / "one.jsonl").read_text(encoding="utf-8") == "old chat\n" and not (history / "two.jsonl").exists()
    assert (memory / "personalities.toml").read_text(encoding="utf-8") == "mine"  # this backup has none
    assert (memory / "vectors.db.bak").exists()  # not ours

    assert aside == root / "backups" / ASIDE
    assert _facts(aside / "vectors.db") == ["likes tea", "likes coffee"]
    assert (aside / "history" / "two.jsonl").exists() and (aside / "mood.json").exists()
    assert {p.name for p in (root / "backups").iterdir()} == {DAY, ASIDE}  # and the backup is still there
    assert _facts(root / "backups" / DAY / NAME / "vectors.db") == ["likes tea"]


def test_a_restore_can_be_undone(root: Path) -> None:
    before = _state(root)
    aside = restore(root / "backups" / DAY / NAME, root=root, now=LATER)
    assert _state(root) != before
    restore(aside, root=root, now=LATER + timedelta(minutes=1))
    after = _state(root)
    assert _facts(root / "memory" / "vectors.db") == ["likes tea", "likes coffee"]
    assert {k: v for k, v in after.items() if not k.endswith(".db")} == {k: v for k, v in before.items() if not k.endswith(".db")}


def test_personalities_in_the_backup_are_restored(root: Path) -> None:
    (root / "backups" / DAY / NAME / "personalities.toml").write_text("older", encoding="utf-8")
    aside = restore(root / "backups" / DAY / NAME, root=root, now=LATER)
    assert (root / "memory" / "personalities.toml").read_text(encoding="utf-8") == "older"
    assert (aside / "personalities.toml").read_text(encoding="utf-8") == "mine"


def test_an_old_write_ahead_log_does_not_stay_beside_the_restored_database(root: Path) -> None:
    (root / "memory" / "vectors.db-wal").write_bytes(b"left by a crash")
    aside = restore(root / "backups" / DAY / NAME, root=root, now=LATER)
    assert not (root / "memory" / "vectors.db-wal").exists() and (aside / "vectors.db-wal").exists()


def test_a_new_pc_without_memory(root: Path, tmp_path: Path) -> None:
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    restore(root / "backups" / DAY / NAME, root=fresh, config=AppConfig(), now=LATER)
    assert _facts(fresh / "memory" / "vectors.db") == ["likes tea"] and (fresh / "history" / "one.jsonl").exists()


@pytest.mark.parametrize("broken", ["damaged", "empty"])
def test_a_bad_backup_changes_nothing(root: Path, broken: str) -> None:
    source = root / "backups" / DAY / NAME
    if broken == "damaged":
        (source / "vectors.db").write_bytes(b"not a database" * 100)
    else:
        source = root / "backups" / "2026-12-21-0000"
        source.mkdir()
    before, folders = _state(root), sorted(p.name for p in (root / "backups").iterdir())
    with pytest.raises(RestoreError):
        restore(source, root=root, now=LATER)
    assert _state(root) == before and sorted(p.name for p in (root / "backups").iterdir()) == folders


@pytest.mark.parametrize("fail_at", [1, 4, 7, 9])
def test_a_failed_rename_is_taken_back(root: Path, monkeypatch: pytest.MonkeyPatch, fail_at: int) -> None:
    before, calls, real = _state(root), [], os.replace

    def replace(source: Path, target: Path) -> None:
        calls.append(source)
        if len(calls) == fail_at:
            raise PermissionError("in use")
        real(source, target)

    monkeypatch.setattr(restore_module.os, "replace", replace)
    with pytest.raises(RestoreError, match="nothing was changed"):
        restore(root / "backups" / DAY / NAME, root=root, now=LATER)
    assert _state(root) == before
    assert [p.name for p in (root / "backups").iterdir()] == [DAY]


@pytest.mark.parametrize("part", ["service", "Discord bot"])
def test_refused_while_neuro_runs(root: Path, monkeypatch: pytest.MonkeyPatch, part: str) -> None:
    monkeypatch.setattr("core.process_control._is_python", lambda pid: pid == 42)
    if part == "service":
        (root / "memory" / "service.json").write_text(json.dumps({"port": 1, "token": "t", "pid": 42}), encoding="utf-8")
    else:
        (root / "memory" / BOT_LOCK_NAME).write_text("42", encoding="utf-8")
    before = _state(root)
    with pytest.raises(RestoreError, match=f"{part} is running"):
        restore(root / "backups" / DAY / NAME, root=root)
    assert _state(root) == before


def test_files_left_by_a_killed_neuro_are_no_obstacle(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("core.process_control._is_python", lambda pid: False)
    (root / "memory" / "service.json").write_text('{"port": 1, "token": "t", "pid": 42}', encoding="utf-8")
    (root / "memory" / BOT_LOCK_NAME).write_text("42", encoding="utf-8")
    restore(root / "backups" / DAY / NAME, root=root)


def test_command(root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    before = _state(root)
    assert main([], root=root) == 0 and NAME in capsys.readouterr().out
    assert main(["2020-01-01-0000"], root=root) == 1
    monkeypatch.setattr("builtins.input", lambda _prompt: "no")
    assert main([NAME], root=root) == 1 and _state(root) == before
    monkeypatch.setattr("builtins.input", lambda _prompt: "yes")
    assert main([NAME], root=root) == 0
    assert _facts(root / "memory" / "vectors.db") == ["likes tea"]
    assert [p.name for p in list_restorable(AppConfig(), root)][0] == NAME
    assert "before-restore-" in capsys.readouterr().out


def test_command_without_backups(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([], root=tmp_path) == 0 and "No backups yet" in capsys.readouterr().out
