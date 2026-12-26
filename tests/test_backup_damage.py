"""Backups when something is wrong: a damaged database, a clock that was wrong, and a restore that was killed."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
from typing import Any

import pytest

from core import restore as restore_module
from core.backups import INCOMPLETE_FILE, last_backup, list_backups, missing_in, run_backup
from core.companion_service import CompanionService
from core.config import AppConfig, BackupSection
from core.fakes import FakeBrain, FakeTTS
from core.features.backups_view import describe_backup
from core.restore import JOURNAL_FILE, RestoreError, files_in_backup, finish_interrupted, restore

NOW = datetime(2026, 12, 22, 20, 15, tzinfo=timezone.utc)
LATER = NOW + timedelta(hours=5)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    for folder in ("memory/diary", "history", "discord_bot"):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / "config.toml").write_text("[backup]\nkeep = 14\n", encoding="utf-8")
    with closing(sqlite3.connect(tmp_path / "memory" / "vectors.db")) as conn:
        conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, content TEXT)")
        conn.execute("INSERT INTO notes (content) VALUES ('likes tea')")
        conn.commit()
    _change(tmp_path, "old")
    return tmp_path


def _change(root: Path, text: str) -> None:
    for name in ("memory/summary.md", "memory/diary/a.md", "history/2026-12-20-1200.jsonl", "discord_bot/thread_registry.json"):
        (root / name).write_text(json.dumps({"text": text}), encoding="utf-8")


def _damage(root: Path) -> None:
    (root / "memory" / "vectors.db").write_bytes(b"not a database" * 100)


def _state(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for folder in ("memory", "history", "discord_bot") for p in (root / folder).rglob("*") if p.is_file()}


def _service(root: Path, now: datetime) -> CompanionService:
    config = AppConfig(backup=BackupSection())
    config.paths.memory_dir = str(root / "memory")
    return CompanionService(config, FakeBrain(), FakeTTS(), clock=now.timestamp, backup_root=root)


def test_a_damaged_database_does_not_stop_the_rest(root: Path) -> None:
    _damage(root)
    path = run_backup(now=NOW, root=root)
    assert set(files_in_backup(path)) == {
        "summary.md", "diary/a.md", "history/2026-12-20-1200.jsonl", "thread_registry.json"}
    assert missing_in(path) == ("vectors.db",) and describe_backup(path)["missing"] == ["vectors.db"]


def test_the_last_good_backup_is_never_pushed_out(root: Path) -> None:
    config = AppConfig(backup=BackupSection(keep=2))
    good = run_backup(now=NOW, root=root, config=config)
    _damage(root)
    for hours in (1, 24, 48, 72, 96):
        last = run_backup(now=NOW + timedelta(hours=hours), root=root, config=config)
    left = list_backups(root / "backups")
    assert left[0] == last and left[-1] == good and len(left) == 3
    restore(good, root=root, now=NOW + timedelta(days=5))
    repaired = run_backup(now=NOW + timedelta(days=6), root=root, config=config)
    assert missing_in(repaired) == () and good not in list_backups(root / "backups")


def test_restoring_an_incomplete_backup_leaves_the_database_alone(root: Path) -> None:
    good = _state(root)["memory/vectors.db"]
    _damage(root)
    source = run_backup(now=NOW, root=root)
    (root / "memory" / "vectors.db").write_bytes(good)
    _change(root, "new")
    before = _state(root)
    aside = restore(source, root=root, now=LATER)
    after = _state(root)
    assert after["memory/vectors.db"] == good and b"old" in after["memory/summary.md"]
    assert b"old" in after["discord_bot/thread_registry.json"]
    restore(aside, root=root, now=LATER + timedelta(minutes=1))  # undone, and the database is still there
    assert _state(root) == before


def test_an_older_backup_without_the_threads_keeps_them(root: Path) -> None:
    source = run_backup(now=NOW, root=root)
    (source / "thread_registry.json").unlink()
    _change(root, "new")
    restore(source, root=root, now=LATER)
    assert b"new" in _state(root)["discord_bot/thread_registry.json"]


def test_a_backup_from_the_future_counts_for_nothing(root: Path) -> None:
    future = root / "backups" / "2031-01-01" / "2031-01-01-0000"
    future.mkdir(parents=True)
    made = [_service(root, NOW + timedelta(hours=hours)).backup_tick() for hours in range(3)]
    assert None not in made
    assert list_backups(root / "backups") == [future, *reversed(made)]  # all of today: the other is no newer day
    found = last_backup(root / "backups", NOW + timedelta(hours=2))
    assert found is not None and found[0] == made[-1]


def test_status_tells_of_the_last_backup_and_of_a_failure(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def backup(server: CompanionService) -> dict[str, Any]:
        return server._default_status()["backup"]  # noqa: SLF001

    server = _service(root, NOW)
    assert backup(server) == {"last_at": None, "error": None}
    server.backup_tick()
    assert backup(server) == {"last_at": NOW.isoformat(), "error": None}

    def full(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk full")

    server = _service(root, LATER)
    with monkeypatch.context() as broken:
        broken.setattr("core.companion_service.run_backup", full)
        server.backup_tick()
    assert backup(server) == {"last_at": NOW.isoformat(), "error": "OSError: disk full"}

    _damage(root)
    _service(root, LATER).backup_tick()
    after_restart = backup(_service(root, LATER))
    assert after_restart["last_at"] == LATER.isoformat() and "vectors.db" in after_restart["error"]


class Killed(BaseException):
    """Nothing of ours runs after it, as after the task manager."""


def _killed_at(rename: int, root: Path, source: Path, monkeypatch: pytest.MonkeyPatch) -> bool:
    """Restore, but the process ends at this rename. False if there are not so many."""
    calls, real = 0, os.replace

    def replace(a: Path, b: Path) -> None:
        nonlocal calls
        calls += 1
        if calls >= rename:
            raise Killed
        real(a, b)

    with monkeypatch.context() as patched:
        patched.setattr(restore_module.os, "replace", replace)
        patched.setattr(restore_module.shutil, "rmtree", lambda *_a, **_k: None)
        try:
            restore(source, root=root, now=LATER)
        except (Killed, RestoreError):
            return True
    return False


def test_a_restore_that_was_killed_is_taken_back(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = run_backup(now=NOW, root=root)
    _change(root, "new")
    before, halfway = _state(root), 0
    for rename in range(3, 40):  # the first is that of the list itself, and before the second is done nothing has to go back
        if not _killed_at(rename, root, source, monkeypatch):
            break
        halfway += _state(root) != before
        assert finish_interrupted(root) is True and _state(root) == before
        assert [p.name for p in (root / "backups").iterdir()] == ["2026-12-22"]
    assert halfway >= 9 and b"old" in _state(root)["memory/summary.md"]
    assert finish_interrupted(root) is False and not (root / "backups" / JOURNAL_FILE).exists()


def test_it_does_not_overwrite_what_was_written_meanwhile(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = run_backup(now=NOW, root=root)
    _change(root, "new")
    assert _killed_at(5, root, source, monkeypatch)
    [aside] = (root / "backups").glob("before-restore-*")
    moved = [name for name in ("vectors.db", "summary.md") if (aside / name).exists()]
    for name in moved:
        (root / "memory" / name).write_text("written meanwhile", encoding="utf-8")
    assert moved and finish_interrupted(root)
    assert all((root / "memory" / name).read_text(encoding="utf-8") == "written meanwhile" for name in moved)
    assert all((aside / name).exists() for name in moved)


def test_no_start_while_a_restore_runs_or_its_list_is_unreadable(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    journal = root / "backups" / JOURNAL_FILE
    journal.parent.mkdir()
    journal.write_text(json.dumps({"pid": 42, "stage": "s", "aside": "a", "moves": []}), encoding="utf-8")
    monkeypatch.setattr("core.process_control._is_python", lambda pid: pid == 42)
    with pytest.raises(RestoreError, match="right now"):
        finish_interrupted(root)
    journal.write_text("{", encoding="utf-8")
    with pytest.raises(RestoreError, match="cannot be read"):
        finish_interrupted(root)
    assert journal.exists()


def test_folders_of_killed_runs_are_removed_after_a_day(root: Path) -> None:
    work = root / "backups"
    for name, age in ((".tmp-old", 2), (".tmp-new", 0), (".restore-old", 2), (".restore-new", 0)):
        (work / name).mkdir(parents=True)
        at = datetime.now().timestamp() - age * 86400
        os.utime(work / name, (at, at))
    run_backup(now=NOW, root=root)
    finish_interrupted(root)
    assert {p.name for p in work.glob(".*")} == {".tmp-new", ".restore-new"}
    assert not (list_backups(work)[0] / INCOMPLETE_FILE).exists()
