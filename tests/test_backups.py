"""Backups of memory and history, and when the service makes them.

All offline and inside ``tmp_path``: every call passes ``root``, so the real ``backups/`` is never touched.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import threading
import time

import pytest

from core import backups, companion_service
from core.backups import BackupError, backup_due, list_backups, run_backup
from core.companion_service import BACKUP_RETRY_S, CompanionService
from core.config import AppConfig, BackupSection, load_config, save_config
from core.fakes import FakeBrain, FakeTTS

NOW = datetime(2026, 12, 22, 20, 15, tzinfo=timezone.utc)
DAY, NAME = "2026-12-22", "2026-12-22-2015"
ROWS = 200


@pytest.fixture(autouse=True)
def _real_backups_untouched() -> Iterator[None]:
    real = backups.REPO_ROOT / "backups"
    before = sorted(p.name for p in real.iterdir()) if real.exists() else None
    yield
    assert (sorted(p.name for p in real.iterdir()) if real.exists() else None) == before


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A repo root with every file that can be backed up, and some that must not be."""
    memory, history = tmp_path / "memory", tmp_path / "history"
    memory.mkdir()
    history.mkdir()
    with closing(sqlite3.connect(memory / "vectors.db")) as conn:
        conn.execute("CREATE TABLE memory_entries (id INTEGER PRIMARY KEY, content TEXT)")
        conn.executemany("INSERT INTO memory_entries (content) VALUES (?)", [("x" * 500,)] * ROWS)
        conn.commit()
    for name in ("summary.md", "mood.json", "idle_state.json", "recent.jsonl", "service.json", "bot.lock"):
        (memory / name).write_text(f"{name} content", encoding="utf-8")
    (history / "2026-12-20-1209.jsonl").write_text("{}\n", encoding="utf-8")
    (history / "2026-12-20-1210.jsonl").write_text("{}\n", encoding="utf-8")
    (history / "last.json").write_text("{}", encoding="utf-8")
    (tmp_path / "config.toml").write_text("[backup]\nkeep = 14\n", encoding="utf-8")
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "service.log").write_text("log", encoding="utf-8")
    return tmp_path


def _files(folder: Path) -> set[str]:
    return {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}


def _count(db: Path) -> int:
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute("SELECT count(*) FROM memory_entries").fetchone()[0]


def _integrity(db: Path) -> str:
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute("PRAGMA integrity_check").fetchone()[0]


def _old_backup(root: Path, made: datetime) -> Path:
    folder = root / "backups" / made.strftime("%Y-%m-%d") / made.strftime("%Y-%m-%d-%H%M")
    folder.mkdir(parents=True)
    os.utime(folder, (made.timestamp(), made.timestamp()))
    return folder


# -------------------------------------------------------------- run_backup


def test_backup_holds_exactly_memory_and_history(root: Path) -> None:
    path = run_backup(now=NOW, root=root)
    assert path == root / "backups" / DAY / NAME
    assert _files(path) == {
        "vectors.db", "summary.md", "mood.json", "idle_state.json", "recent.jsonl",
        "history/2026-12-20-1209.jsonl", "history/2026-12-20-1210.jsonl",
    }
    assert (path / "summary.md").read_text(encoding="utf-8") == "summary.md content"


def test_missing_small_files_are_skipped(root: Path) -> None:
    (root / "memory" / "mood.json").unlink()
    (root / "memory" / "idle_state.json").unlink()
    names = _files(run_backup(now=NOW, root=root))
    assert not names & {"mood.json", "idle_state.json"} and {"summary.md", "recent.jsonl"} <= names


def test_dest_root_argument_and_default_name(root: Path, tmp_path: Path) -> None:
    before = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    path = run_backup(tmp_path / "elsewhere" / "deep", root=root)
    made = datetime.strptime(path.name, "%Y-%m-%d-%H%M").replace(tzinfo=timezone.utc)
    assert path.parent == tmp_path / "elsewhere" / "deep" / path.name[:10]
    assert before <= made <= datetime.now(timezone.utc)
    assert not (root / "backups").exists()


def test_copied_database_is_valid(root: Path) -> None:
    copy = run_backup(now=NOW, root=root) / "vectors.db"
    assert _count(copy) == _count(root / "memory" / "vectors.db") == ROWS
    assert _integrity(copy) == "ok"


def test_backup_while_another_connection_writes(root: Path) -> None:
    db = root / "memory" / "vectors.db"
    stop, writing = threading.Event(), threading.Event()
    errors: list[Exception] = []

    def write() -> None:
        try:
            with closing(sqlite3.connect(db, timeout=30)) as conn:
                while not stop.is_set():
                    conn.executemany("INSERT INTO memory_entries (content) VALUES (?)", [("y" * 500,)] * 20)
                    conn.commit()
                    writing.set()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    writer = threading.Thread(target=write)
    writer.start()
    try:
        assert writing.wait(10)
        paths = [run_backup(now=NOW + timedelta(minutes=i), root=root) for i in range(5)]
    finally:
        stop.set()
        writer.join(30)
    assert errors == []
    for path in paths:
        assert _integrity(path / "vectors.db") == "ok"
        count = _count(path / "vectors.db")
        assert count > ROWS and (count - ROWS) % 20 == 0  # whole transactions only


def test_database_that_stays_locked_gives_up(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backups, "LOCK_TIMEOUT_S", 0.1)
    with closing(sqlite3.connect(root / "memory" / "vectors.db")) as other:
        other.execute("BEGIN EXCLUSIVE")
        with pytest.raises(BackupError, match="locked"):
            run_backup(now=NOW, root=root)
    assert list((root / "backups").iterdir()) == []


def test_rotation_keeps_the_most_recent(root: Path) -> None:
    old = [_old_backup(root, NOW - timedelta(days=d)) for d in range(1, 21)]  # newest first, one a day
    (root / "backups" / "my-notes").mkdir()
    (root / "backups" / "2026-01-01").mkdir()
    path = run_backup(now=NOW, root=root)
    assert list_backups(root / "backups") == [path, *old[:13]]  # 14 with the new one
    assert not any(p.exists() for p in old[13:])
    assert (root / "backups" / "my-notes").exists() and (root / "backups" / "2026-01-01").exists()


def test_all_of_today_is_kept_and_only_the_last_of_an_earlier_day(root: Path) -> None:
    today = [_old_backup(root, NOW - timedelta(hours=h)) for h in range(1, 5)]
    yesterday = [_old_backup(root, NOW - timedelta(days=1, hours=h)) for h in range(3)]
    before = [_old_backup(root, NOW - timedelta(days=2, hours=h)) for h in range(3)]
    path = run_backup(now=NOW, root=root, config=AppConfig(backup=BackupSection(keep=2)))
    assert list_backups(root / "backups") == [path, *today, yesterday[0]]
    assert not any(p.exists() for p in before) and not before[0].parent.exists()  # nor an empty folder for that day
    # The first backup of the next day thins this one out.
    later = run_backup(now=NOW + timedelta(hours=4), root=root, config=AppConfig(backup=BackupSection(keep=2)))
    assert list_backups(root / "backups") == [later, path]


def test_backups_from_before_there_were_folders_for_the_days(root: Path) -> None:
    flat = [root / "backups" / name for name in ("2026-12-21-1100", "2026-12-21-1000", "2026-12-20-1000")]
    for folder in flat:
        folder.mkdir(parents=True)
    path = run_backup(now=NOW, root=root)
    assert list_backups(root / "backups") == [path, flat[0], flat[2]]



def test_rotation_never_deletes_the_new_backup(root: Path) -> None:
    old = _old_backup(root, NOW - timedelta(days=1))
    path = run_backup(now=NOW, root=root, config=AppConfig(backup=BackupSection(keep=0)))
    assert path.exists() and not old.exists()


def test_failure_while_copying_leaves_nothing(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def broken(src: Path, dst: Path) -> None:
        seen.append([p.name for p in (root / "backups").iterdir()])
        raise OSError("disk full")

    monkeypatch.setattr(backups.shutil, "copy2", broken)
    with pytest.raises(OSError, match="disk full"):
        run_backup(now=NOW, root=root)
    assert seen == [[f".tmp-{NAME}"]]  # it was half built, under its temporary name
    assert list((root / "backups").iterdir()) == []


def test_corrupt_copy_is_rejected(root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(backups, "integrity_check", lambda path: "corrupt")
    path = run_backup(now=NOW, root=root)
    assert not (path / "vectors.db").exists() and (path / "summary.md").exists()
    assert "vectors.db is damaged (corrupt)" in capsys.readouterr().err


def test_missing_database_is_skipped_with_a_warning(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (root / "memory" / "vectors.db").unlink()
    names = _files(run_backup(now=NOW, root=root))
    assert "vectors.db" not in names and {"summary.md", "history/2026-12-20-1209.jsonl"} <= names
    assert "vectors.db does not exist" in capsys.readouterr().err
    assert not (root / "memory" / "vectors.db").exists()  # not created by looking for it


def test_missing_history_is_skipped(root: Path) -> None:
    for file in (root / "history").iterdir():
        file.unlink()
    (root / "history").rmdir()
    path = run_backup(now=NOW, root=root)
    assert (path / "vectors.db").exists() and not (path / "history").exists()


@pytest.mark.parametrize("include", [True, False])
def test_config_only_when_asked_for(root: Path, include: bool) -> None:
    (root / "config.toml").write_text(f"[backup]\ninclude_config = {str(include).lower()}\n", encoding="utf-8")
    assert (run_backup(now=NOW, root=root) / "config.toml").exists() is include


def test_second_backup_in_the_same_minute_keeps_the_first(root: Path) -> None:
    path = run_backup(now=NOW, root=root)
    with pytest.raises(BackupError, match="already exists"):
        run_backup(now=NOW, root=root)
    assert list_backups(root / "backups") == [path] and _count(path / "vectors.db") == ROWS


def test_backup_due(root: Path) -> None:
    dest = root / "backups"
    assert backup_due(dest, NOW, 24)  # none yet
    _old_backup(root, NOW)
    assert not backup_due(dest, NOW + timedelta(minutes=59), 1) and backup_due(dest, NOW + timedelta(hours=1), 1)
    assert not backup_due(dest, NOW + timedelta(hours=23), 24) and backup_due(dest, NOW + timedelta(hours=24), 24)
    assert not backup_due(dest, NOW + timedelta(minutes=1), 0)  # not on every tick
    (dest / "9999-99-99-9999").mkdir()
    assert not backup_due(dest, datetime.now(timezone.utc), 1)


# ------------------------------------------------------------------ config


def test_config_section(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    assert load_config(path).backup == BackupSection(True, 1.0, 14, "backups", False)
    path.write_text("[backup]\nenabled = false\nevery_hours = 12\nkeep = 3\npath = 'b'\ninclude_config = true\n",
                    encoding="utf-8")
    config = load_config(path)
    assert config.backup == BackupSection(False, 12.0, 3, "b", True)
    save_config(config, path)  # a save from the terminal keeps the section
    assert load_config(path).backup == config.backup


# ----------------------------------------------------------------- service


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now.timestamp()


def _service(root: Path | None, clock: Clock | None = None, **backup: object) -> CompanionService:
    config = AppConfig(backup=BackupSection(**backup))  # type: ignore[arg-type]
    return CompanionService(config, FakeBrain(), FakeTTS(), clock=clock or Clock(NOW), backup_root=root)


def test_tick_makes_a_backup_every_hour_and_logs_it(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    clock = Clock(NOW)
    server = _service(root, clock)
    path = server.backup_tick()
    assert path == root / "backups" / DAY / NAME
    assert "backup made" in capsys.readouterr().err

    clock.now = NOW + timedelta(minutes=30)
    assert server.backup_tick() is None and _service(root, clock).backup_tick() is None  # nor after a restart
    clock.now = NOW + timedelta(hours=1)
    second = server.backup_tick()
    assert second is not None and list_backups(root / "backups") == [second, path]

    entries = [json.loads(line) for line in (root / "logs" / "backups.log").read_text(encoding="utf-8").splitlines()]
    assert [e["path"] for e in entries] == [str(path), str(second)]
    assert entries[0]["ts"] == NOW.isoformat()
    assert entries[0]["size_bytes"] == sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def test_failed_backup_is_logged_and_retried_later(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clock = Clock(NOW)
    server = _service(root, clock)
    def full(src: Path, dst: Path) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as broken:
        broken.setattr(backups.shutil, "copy2", full)
        assert server.backup_tick() is None
        assert "disk full" in capsys.readouterr().err
        clock.now += timedelta(seconds=30)
        assert server.backup_tick() is None and capsys.readouterr().err == ""  # not on every tick
    assert not (root / "logs" / "backups.log").exists()
    clock.now = NOW + timedelta(seconds=BACKUP_RETRY_S)
    assert server.backup_tick() is not None


@pytest.mark.parametrize("disabled", ["config", "no root"])
def test_disabled(root: Path, monkeypatch: pytest.MonkeyPatch, disabled: str) -> None:
    calls: list[object] = []
    monkeypatch.setattr(companion_service, "run_backup", lambda *a, **k: calls.append(a))
    server = _service(None) if disabled == "no root" else _service(root, enabled=False)
    assert server.backup_tick() is None
    assert calls == [] and not (root / "backups").exists()


async def test_service_start_makes_the_backup(root: Path) -> None:
    for _ in range(2):  # the second start is a restart on the same day
        server = _service(root)
        await server.start(port=0)
        try:
            deadline = time.monotonic() + 5
            while not list_backups(root / "backups") and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)
        finally:
            await server.stop()
        assert [p.name for p in list_backups(root / "backups")] == [NAME]


def test_the_files_of_the_features_are_backed_up(root: Path) -> None:
    memory = root / "memory"
    with closing(sqlite3.connect(memory / "doc_vectors.db")) as conn:
        conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY)")
        conn.commit()
    names = ("reminders.json", "notes_to_self.md", "curiosity.json", "consolidation.json", "mood_history.jsonl",
             "diary/2026-12-22.md", "relationships/owner.md", "summaries/42.md", "persona_notes.md", "personality.json",
             "brief_state.json", "reminders_inbox/1-a.json")
    for name in names:
        (memory / name).parent.mkdir(exist_ok=True)
        (memory / name).write_text(name, encoding="utf-8")
    (memory / "diary" / "2026-12-22.md.tmp").write_text("half", encoding="utf-8")
    made = _files(run_backup(now=NOW, config=AppConfig(), root=root))
    assert {*names, "doc_vectors.db", "vectors.db"} <= made
    assert not any(name.endswith(".tmp") for name in made)
    assert _integrity(root / "backups" / DAY / NAME / "doc_vectors.db") == "ok"
