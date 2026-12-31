"""Backups of memory and chat history: a folder per day, and in it one per backup (UTC).

``run_backup`` makes one; the companion service decides when (``CompanionService.backup_tick``)::

    backups/2026-12-22/2026-12-22-2015/
        vectors.db                                          copied with SQLite's backup API, then checked
        doc_vectors.db                                      the same way, if /doc was used
        summary.md  mood.json  idle_state.json  recent.jsonl  and the other files in MEMORY_FILES
        diary/  relationships/  summaries/  reflections/    the folders in MEMORY_DIRS
        reminders_inbox/*.json                              reminders that the bot has not taken over yet
        history/*.jsonl
        thread_registry.json                                which Discord thread is which roleplay
        config.toml                                         only with [backup] include_config = true
        incomplete.json                                     only if a database was damaged: the names of those that are missing

A backup is built in ``.tmp-<name>`` and renamed when it is complete, so a folder with a proper name is
always a whole backup, except for what its ``incomplete.json`` names. The folder names are the only record of when backups were made: there is no
state file to lose or to get out of step. All backups of the current day (UTC) are kept, and of each day before only the last.
The last one that is not incomplete always stays, and one that is dated in the future (the clock was wrong) counts for nothing.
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
import time

from core.config import DEFAULT_CONFIG_PATH, AppConfig, load_config
from core.history import DEFAULT_HISTORY_DIR

REPO_ROOT = Path(__file__).resolve().parent.parent
DATABASES = ("vectors.db", "doc_vectors.db")
MEMORY_FILES = (
    "summary.md", "mood.json", "idle_state.json", "recent.jsonl", "mood_history.jsonl", "reminders.json",
    "notes_to_self.md", "persona_notes.md", "personality.json", "personalities.toml", "curiosity.json", "consolidation.json",
    "reflection.json", "episodes.jsonl", "episodes_waiting.jsonl",
    "brief_state.json", "curiosity_offers.json", "brain_view.json",
)
REGISTRY_FILE = "thread_registry.json"  # of the bot, in ``discord_bot/``
INCOMPLETE_FILE = "incomplete.json"
MEMORY_DIRS = ("diary", "relationships", "summaries", "reflections")  # of .md files
NAME_FORMAT = "%Y-%m-%d-%H%M"
MIN_EVERY_HOURS = 0.25
LOCK_TIMEOUT_S = 10.0  # how long another process may keep vectors.db locked before the backup gives up
LEFTOVER_AGE_S = 24 * 3600.0  # then nobody works on a temporary folder any more
_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_NAME_RE = re.compile(r"\d{4}-\d{2}-\d{2}-\d{4}")


class BackupError(RuntimeError):
    """The backup was not made."""


class DatabaseLocked(BackupError):
    """That passes, so there is no need for a backup without it."""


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


def missing_in(backup: Path) -> tuple[str, ...]:
    """The databases that this backup is without because they were damaged."""
    try:
        names = json.loads((backup / INCOMPLETE_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ()
    except (OSError, ValueError):
        return DATABASES
    return tuple(name for name in DATABASES if isinstance(names, list) and name in names)


def _made(backup: Path) -> datetime:
    try:
        return datetime.strptime(backup.name, NAME_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:  # digits that are no date
        return datetime.fromtimestamp(backup.stat().st_mtime, timezone.utc)


def last_backup(dest_root: Path, now: datetime) -> tuple[Path, datetime] | None:
    """The newest one that is not from the future, and when it was made."""
    return next(((path, made) for path in list_backups(dest_root) if (made := _made(path)) <= now), None)


def backup_due(dest_root: Path, now: datetime, every_hours: float) -> bool:
    """The last backup, if any, is at least ``every_hours`` old."""
    last = last_backup(dest_root, now)
    return last is None or now - last[1] >= timedelta(hours=max(MIN_EVERY_HOURS, every_hours))


def _give_up_if_locked(status: int, _remaining: int, _total: int) -> None:
    # Connection.backup() retries a locked database forever; SQLite already waited LOCK_TIMEOUT_S.
    if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        raise DatabaseLocked(f"the database was locked for {LOCK_TIMEOUT_S:.0f} s")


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


def _copy_checked(source: Path, target: Path) -> str | None:
    """Copy a database. If it is damaged there is no copy, and this returns what is wrong with it."""
    try:
        copy_database(source, target)
        problem = integrity_check(target)
    except sqlite3.Error as exc:
        code = (getattr(exc, "sqlite_errorcode", None) or 0) & 0xFF
        if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise DatabaseLocked(f"the database was locked for {LOCK_TIMEOUT_S:.0f} s") from exc
        if code == sqlite3.SQLITE_FULL:  # the disk is, and that is not the database's fault
            raise
        problem = str(exc)
    if problem == "ok":
        return None
    target.unlink(missing_ok=True)
    return problem.partition("\n")[0]


def _build(tmp_dir: Path, config: AppConfig, root: Path) -> None:
    memory_dir = root / config.paths.memory_dir
    missing = []
    for name in DATABASES:
        database = memory_dir / name
        if database.exists():  # connecting to a missing file would create it
            if problem := _copy_checked(database, tmp_dir / name):
                print(f"backup warning: {name} is damaged ({problem}), so this backup is without it", file=sys.stderr)
                missing.append(name)
        elif name == "vectors.db":
            print(f"backup warning: {database} does not exist, skipped", file=sys.stderr)

    if missing:
        (tmp_dir / INCOMPLETE_FILE).write_text(json.dumps(missing), encoding="utf-8")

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
    if (registry := root / "discord_bot" / REGISTRY_FILE).exists():
        shutil.copy2(registry, tmp_dir / REGISTRY_FILE)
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
    """All but those of the newest day, and the last one of each of the ``keep_days - 1`` days before. ``backups``: newest first.

    An incomplete one is the last of its day only if the day has no other, and never replaces the last complete one of all.
    """
    days: dict[str, list[Path]] = {}
    for path in backups:
        days.setdefault(path.name[:10], []).append(path)
    first_complete = lambda paths: next((path for path in paths if not missing_in(path)), None)  # noqa: E731
    kept = {first_complete(backups)}
    for index, made in enumerate(list(days.values())[:max(1, keep_days)]):  # never delete the backup just made
        kept |= {first_complete(made) or made[0]} if index else set(made)
    return [path for path in backups if path not in kept]


def _rotate(dest_root: Path, keep_days: int, now: datetime) -> None:
    for old in _outdated([path for path in list_backups(dest_root) if _made(path) <= now], keep_days):
        try:
            shutil.rmtree(old)
            if old.parent != dest_root and not any(old.parent.iterdir()):
                old.parent.rmdir()
        except OSError as exc:  # e.g. a file in it is open; the new backup is fine, so try again next time
            print(f"backup warning: could not delete old backup {old.name} ({exc})", file=sys.stderr)


def remove_leftovers(folder: Path, prefix: str) -> None:
    """Delete the temporary folders of runs that were killed."""
    for path in folder.glob(f"{prefix}*"):
        try:
            if path.is_dir() and time.time() - path.stat().st_mtime > LEFTOVER_AGE_S:
                shutil.rmtree(path)
        except OSError as exc:  # next time
            print(f"backup warning: could not delete {path.name} ({type(exc).__name__})", file=sys.stderr)


def run_backup(
    dest_root: Path | None = None,
    now: datetime | None = None,
    *,
    config: AppConfig | None = None,
    root: Path = REPO_ROOT,
) -> Path:
    """Make one backup, delete those that ``[backup] keep`` does not keep, and return the new folder.

    ``root`` is where ``memory/``, ``history/`` and ``config.toml`` are. Raises if the backup could not be
    made; nothing is left behind then. A damaged database does not stop it: see ``missing_in``.
    """
    now = now or _utc_now()
    config = config if config is not None else load_config(root / DEFAULT_CONFIG_PATH)
    dest_root = Path(dest_root) if dest_root is not None else backup_dir(config, root)
    dest_root.mkdir(parents=True, exist_ok=True)
    name = now.strftime(NAME_FORMAT)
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
    _rotate(dest_root, config.backup.keep, now)
    remove_leftovers(dest_root, ".tmp-")
    return final


def log_backup(path: Path, log_path: Path, now: datetime | None = None) -> int:
    """Append ``ts``, ``path`` and ``size_bytes`` to ``log_path`` as one JSON line; returns the size."""
    size = sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
    entry = {"ts": (now or _utc_now()).isoformat(), "path": str(path), "size_bytes": size}
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return size
