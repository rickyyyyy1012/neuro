"""Backups of memory and chat history: a folder per day, and in it one per backup (UTC).

``run_backup`` makes one; the companion service decides when (``CompanionService.backup_tick``)::

    backups/2026-12-22/2026-12-22-2015/
        vectors.db                                          copied with SQLite's backup API, then checked
        doc_vectors.db                                      the same way, if /doc was used
        summary.md  mood.json  idle_state.json  recent.jsonl  and the other files in MEMORY_FILES
        diary/  relationships/  summaries/  reflections/    the folders in MEMORY_DIRS
        reminders_inbox/*.json                              reminders that the bot has not taken over yet
        history/*.jsonl
        config.toml                                         only with [backup] include_config = true

A backup is built in ``.tmp-<name>`` and renamed when it is complete, so a folder with a proper name is
always a whole backup. The folder names are the only record of when backups were made: there is no
state file to lose or to get out of step. All backups of the current day (UTC) are kept, and of each day before only the last.
Backups from before there were folders for the days are directly in ``backups/``, and count like the others.

Run one by hand with ``python -c "from core.backups import run_backup; print(run_backup())"``.
``core/restore.py`` puts one back.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys

from core.config import DEFAULT_CONFIG_PATH, AppConfig, load_config
from core.history import DEFAULT_HISTORY_DIR

REPO_ROOT = Path(__file__).resolve().parent.parent
DATABASES = ("vectors.db", "doc_vectors.db")
MEMORY_FILES = (
    "summary.md", "mood.json", "idle_state.json", "recent.jsonl", "mood_history.jsonl", "reminders.json",
    "notes_to_self.md", "persona_notes.md", "personality.json", "personalities.toml", "curiosity.json", "consolidation.json",
    "reflection.json", "episodes.jsonl", "episodes_waiting.jsonl",
    "brief_state.json", "curiosity_offers.json",
)
MEMORY_DIRS = ("diary", "relationships", "summaries", "reflections")  # of .md files
NAME_FORMAT = "%Y-%m-%d-%H%M"
MIN_EVERY_HOURS = 0.25
LOCK_TIMEOUT_S = 10.0  # how long another process may keep vectors.db locked before the backup gives up
_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_NAME_RE = re.compile(r"\d{4}-\d{2}-\d{2}-\d{4}")


class BackupError(RuntimeError):
    """The backup was not made."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def backup_dir(config: AppConfig, root: Path = REPO_ROOT) -> Path:
    """``[backup] path``, relative to the repo root."""
    return root / config.backup.path


def list_backups(dest_root: Path) -> list[Path]:
    """Finished backups, newest first. Anything not named like a backup is ignored."""
    if not dest_root.is_dir():
        return []
    days = [dest_root, *(p for p in dest_root.iterdir() if _DAY_RE.fullmatch(p.name) and p.is_dir())]
    found = [p for day in days for p in day.iterdir() if _NAME_RE.fullmatch(p.name) and p.is_dir()]
    return sorted(found, key=lambda p: p.name, reverse=True)


def backup_due(dest_root: Path, now: datetime, every_hours: float) -> bool:
    """The last backup, if any, is at least ``every_hours`` old."""
    backups = list_backups(dest_root)
    if not backups:
        return True
    try:
        last = datetime.strptime(backups[0].name, NAME_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:  # digits that are no date
        last = datetime.fromtimestamp(backups[0].stat().st_mtime, timezone.utc)
    return now - last >= timedelta(hours=max(MIN_EVERY_HOURS, every_hours))


def _give_up_if_locked(status: int, _remaining: int, _total: int) -> None:
    # Connection.backup() retries a locked database forever; SQLite already waited LOCK_TIMEOUT_S.
    if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        raise BackupError(f"the database was locked for {LOCK_TIMEOUT_S:.0f} s")


def copy_database(source: Path, target: Path) -> None:
    """Consistent copy, also while another connection is writing to ``source``."""
    src = sqlite3.connect(source, timeout=LOCK_TIMEOUT_S)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst, progress=_give_up_if_locked)
        finally:
            dst.close()
    finally:
        src.close()


def integrity_check(path: Path) -> str:
    conn = sqlite3.connect(path)
    try:
        return str(conn.execute("PRAGMA integrity_check").fetchone()[0])
    finally:
        conn.close()


def _build(tmp_dir: Path, config: AppConfig, root: Path) -> None:
    memory_dir = root / config.paths.memory_dir
    for name in DATABASES:
        database = memory_dir / name
        if database.exists():  # connecting to a missing file would create it
            copy_database(database, tmp_dir / name)
            result = integrity_check(tmp_dir / name)
            if result != "ok":
                raise BackupError(f"integrity_check failed: {result}")
        elif name == "vectors.db":
            print(f"backup warning: {database} does not exist, skipped", file=sys.stderr)

    # Before reminders.json: the bot moves them there, and one that is in both is not taken twice.
    for file in (memory_dir / "reminders_inbox").glob("*.json"):
        (tmp_dir / "reminders_inbox").mkdir(exist_ok=True)
        try:
            shutil.copy2(file, tmp_dir / "reminders_inbox" / file.name)
        except FileNotFoundError:  # moved just now
            pass
    for name in MEMORY_FILES:
        if (memory_dir / name).exists():
            shutil.copy2(memory_dir / name, tmp_dir / name)
    for name in MEMORY_DIRS:
        for file in (memory_dir / name).glob("*.md"):
            (tmp_dir / name).mkdir(exist_ok=True)
            shutil.copy2(file, tmp_dir / name / file.name)

    history_dir = root / DEFAULT_HISTORY_DIR
    if history_dir.is_dir():
        (tmp_dir / "history").mkdir()
        for chat in history_dir.glob("*.jsonl"):
            shutil.copy2(chat, tmp_dir / "history" / chat.name)

    if config.backup.include_config and (root / DEFAULT_CONFIG_PATH).exists():
        shutil.copy2(root / DEFAULT_CONFIG_PATH, tmp_dir / "config.toml")


def _outdated(backups: list[Path], keep_days: int) -> list[Path]:
    """All but those of the newest day, and the last one of each of the ``keep_days - 1`` days before. ``backups``: newest first."""
    days: dict[str, list[Path]] = {}
    for path in backups:
        days.setdefault(path.name[:10], []).append(path)
    kept = max(1, keep_days)  # never delete the backup just made
    return [path for index, made in enumerate(days.values()) for path in made[0 if index >= kept else 1 if index else len(made):]]


def _rotate(dest_root: Path, keep_days: int) -> None:
    for old in _outdated(list_backups(dest_root), keep_days):
        try:
            shutil.rmtree(old)
            if old.parent != dest_root and not any(old.parent.iterdir()):
                old.parent.rmdir()
        except OSError as exc:  # e.g. a file in it is open; the new backup is fine, so try again next time
            print(f"backup warning: could not delete old backup {old.name} ({exc})", file=sys.stderr)


def run_backup(
    dest_root: Path | None = None,
    now: datetime | None = None,
    *,
    config: AppConfig | None = None,
    root: Path = REPO_ROOT,
) -> Path:
    """Make one backup, delete those that ``[backup] keep`` does not keep, and return the new folder.

    ``root`` is where ``memory/``, ``history/`` and ``config.toml`` are. Raises if the backup could not be
    made; nothing is left behind then.
    """
    config = config if config is not None else load_config(root / DEFAULT_CONFIG_PATH)
    dest_root = Path(dest_root) if dest_root is not None else backup_dir(config, root)
    dest_root.mkdir(parents=True, exist_ok=True)
    name = (now or _utc_now()).strftime(NAME_FORMAT)
    final = dest_root / name[:10] / name
    if any(backup.name == name for backup in list_backups(dest_root)):
        raise BackupError(f"backup {name} already exists")

    tmp_dir = dest_root / f".tmp-{name}"
    tmp_dir.mkdir()  # outside the try: if it exists, another process is building it
    try:
        _build(tmp_dir, config, root)
        final.parent.mkdir(exist_ok=True)
        os.replace(tmp_dir, final)
    except BaseException:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
    _rotate(dest_root, config.backup.keep)
    return final


def log_backup(path: Path, log_path: Path, now: datetime | None = None) -> int:
    """Append ``ts``, ``path`` and ``size_bytes`` to ``log_path`` as one JSON line; returns the size."""
    size = sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
    entry = {"ts": (now or _utc_now()).isoformat(), "path": str(path), "size_bytes": size}
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return size
