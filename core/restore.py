"""Put a backup of memory and chat history back (``core/backups.py`` makes them)::

    python -m core.restore                      list what can be restored
    python -m core.restore 2026-12-22-2015      restore that one, after a question (--yes: without)

Neuro must not run. The result is the state of that day: a chat or a fact from after the backup is gone from memory and
history. Nothing is deleted, though: what was there is moved to ``backups/before-restore-<time>/``, which is laid out like a
backup and can be restored in the same way, to undo it. Those folders are never rotated away.

The backup is first copied and checked beside the real files, which are then swapped by renaming. If a rename fails,
the ones before it are taken back. While that goes on ``backups/restoring.json`` lists the renames: if the process is killed, the
next start of the service or the terminal, or the next restore, takes them back (``finish_interrupted``).

``config.toml`` is left alone, also if the backup has one. ``personalities.toml``, ``brain_view.json`` (how the brain page looks) and
the bot's ``thread_registry.json`` are left alone if the backup has none, because older backups were made without them, and so is a database that was damaged when the
backup was made.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys

from core.backups import (
    DATABASES, INCOMPLETE_FILE, MEMORY_DIRS, MEMORY_FILES, REGISTRY_FILE, REPO_ROOT, BackupError, backup_dir, copy_database,
    integrity_check, list_backups, missing_in, remove_leftovers,
)
from core.config import DEFAULT_CONFIG_PATH, AppConfig, load_config
from core.history import DEFAULT_HISTORY_DIR
from core.process_control import BOT_LOCK_NAME, is_live_python, live_pid
from core.service_link import SERVICE_FILE_NAME

ASIDE_PREFIX = "before-restore-"
STAGE_PREFIX = ".restore-"
JOURNAL_FILE = "restoring.json"
KEPT_IF_MISSING = ("personalities.toml", "brain_view.json", REGISTRY_FILE)
_FOLDERS = (*MEMORY_DIRS, "reminders_inbox")
_SQLITE_SUFFIXES = ("", "-wal", "-shm", "-journal")  # an old -wal beside a restored database would damage it


class RestoreError(RuntimeError):
    """Nothing was restored."""


def kept_if_missing(source: Path) -> tuple[str, ...]:
    """What stays as it is if ``source`` does not have it. Everything else that it does not have goes."""
    return (*KEPT_IF_MISSING, *missing_in(source))


def list_restorable(config: AppConfig, root: Path = REPO_ROOT) -> list[Path]:
    """The backups, newest first, then what earlier restores replaced, newest first."""
    aside = sorted((p for p in _work_dir(root).glob(f"{ASIDE_PREFIX}*") if p.is_dir()), key=lambda p: p.name, reverse=True)
    return [*list_backups(backup_dir(config, root)), *aside]


def _work_dir(root: Path) -> Path:
    """On the disk of ``memory/``, unlike perhaps ``[backup] path``: only there a rename is all or nothing. Gitignored."""
    return root / "backups"


def _drive(path: Path) -> int:
    """The number of the disk that ``path`` is on, or will be on."""
    while not path.exists() and path != path.parent:
        path = path.parent
    return path.stat().st_dev if path.exists() else -1  # a drive that is not connected


def files_in_backup(source: Path) -> dict[str, Path]:
    """What ``restore`` takes from a backup, by its path in there."""
    found = [source / name for name in (*DATABASES, *MEMORY_FILES, REGISTRY_FILE)]
    found += [file for name in _FOLDERS for file in (source / name).rglob("*")]
    found += (source / "history").glob("*.jsonl")
    return {file.relative_to(source).as_posix(): file for file in found if file.is_file()}


def files_in_use(config: AppConfig, root: Path = REPO_ROOT) -> dict[str, Path]:
    """What ``restore`` would move away, by the path it has in a backup."""
    memory_dir, history_dir = root / config.paths.memory_dir, root / DEFAULT_HISTORY_DIR
    found = files_in_backup(memory_dir)
    found = {name: file for name, file in found.items() if not name.startswith("history/")}
    if (registry := root / "discord_bot" / REGISTRY_FILE).is_file():
        found[REGISTRY_FILE] = registry
    return found | {f"history/{chat.name}": chat for chat in history_dir.glob("*.jsonl")}


def running(memory_dir: Path) -> str | None:
    """Which part of Neuro still runs, if any."""
    if live_pid(memory_dir / BOT_LOCK_NAME) is not None:
        return "Discord bot"
    try:
        pid = int(json.loads((memory_dir / SERVICE_FILE_NAME).read_text(encoding="utf-8"))["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return "service" if is_live_python(pid) else None


def _stage(source: Path, stage: Path) -> None:
    """Copy what we restore from ``source``, and check the databases."""
    for name in DATABASES:
        if (source / name).exists():
            copy_database(source / name, stage / name)
            result = integrity_check(stage / name)
            if result != "ok":
                raise RestoreError(f"{name} in this backup is damaged: {result}")
    for name in (*MEMORY_FILES, REGISTRY_FILE):
        if (source / name).is_file():
            shutil.copy2(source / name, stage / name)
    for name in _FOLDERS:
        if (source / name).is_dir():
            shutil.copytree(source / name, stage / name)
    (stage / "history").mkdir()
    for chat in (source / "history").glob("*.jsonl"):
        shutil.copy2(chat, stage / "history" / chat.name)
    if not any(path.is_file() for path in stage.rglob("*")):
        raise RestoreError("this backup is empty")


def _undo(moves: Sequence[tuple[Path, Path]]) -> None:
    for source, target in reversed(moves):
        # It was done if what it moved is now there, and no longer here. Else it was not, or it is taken back already.
        if target.exists() and not source.exists():
            os.replace(target, source)


def finish_interrupted(root: Path = REPO_ROOT) -> bool:
    """Take back a restore that was killed half-way. True if there was one. ``RestoreError``: Neuro must not start now."""
    work = _work_dir(root)
    journal = work / JOURNAL_FILE
    if not journal.exists():
        remove_leftovers(work, STAGE_PREFIX)
        return False
    try:
        state = json.loads(journal.read_text(encoding="utf-8"))
        pid, stage, aside = int(state["pid"]), Path(state["stage"]), Path(state["aside"])
        moves = [(Path(source), Path(target)) for source, target in state["moves"]]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RestoreError(f"A restore was interrupted, and {journal} cannot be read ({type(exc).__name__}). "
                           f"What was there before is in {work / (ASIDE_PREFIX + '*')}") from exc
    if pid != os.getpid() and is_live_python(pid):
        raise RestoreError("A backup is being restored right now. Try again when that is done")
    try:
        _undo(moves)
        journal.unlink()
    except OSError as exc:
        raise RestoreError(f"A restore was interrupted and could not be taken back ({exc}). Try again; "
                           f"what was there before is in {aside}") from exc
    shutil.rmtree(stage, ignore_errors=True)
    if _has_files(aside):  # something new was written in the place of a file meanwhile
        note = f"What could not go back is in {aside}"
    else:
        shutil.rmtree(aside, ignore_errors=True)
        note = "Everything is as it was before"
    print(f"restore: an interrupted restore was taken back. {note}", file=sys.stderr)
    return True


def _has_files(folder: Path) -> bool:
    return any(path.is_file() and path.name != INCOMPLETE_FILE for path in folder.rglob("*"))


def _swap(stage: Path, aside: Path, memory_dir: Path, history_dir: Path, registry: Path, keep: Sequence[str]) -> None:
    """Move the real files to ``aside`` and those in ``stage`` to their place, or change nothing."""
    stays = {name for name in keep if not (stage / name).exists()}
    names = [name + suffix for name in DATABASES if name not in stays for suffix in _SQLITE_SUFFIXES]
    names += [name for name in MEMORY_FILES if name not in stays]
    names += _FOLDERS
    moves = [(memory_dir / name, aside / name) for name in names if (memory_dir / name).exists()]
    moves += [(chat, aside / "history" / chat.name) for chat in history_dir.glob("*.jsonl")]
    if registry.exists() and REGISTRY_FILE not in stays:
        moves.append((registry, aside / REGISTRY_FILE))
    moves += [(path, registry if path.name == REGISTRY_FILE else memory_dir / path.name)
              for path in stage.iterdir() if path.name != "history"]
    moves += [(chat, history_dir / chat.name) for chat in (stage / "history").iterdir()]

    journal = aside.parent / JOURNAL_FILE
    state = {"pid": os.getpid(), "stage": str(stage), "aside": str(aside), "moves": [[str(a), str(b)] for a, b in moves]}
    unfinished = journal.with_suffix(".tmp")
    done: list[tuple[Path, Path]] = []
    try:
        if unsaved := [name for name in DATABASES if name in stays]:  # to undo this restore must leave them alone too
            (aside / INCOMPLETE_FILE).write_text(json.dumps(unsaved), encoding="utf-8")
        unfinished.write_text(json.dumps(state), encoding="utf-8")
        os.replace(unfinished, journal)
        for source, target in moves:
            os.replace(source, target)
            done.append((source, target))
    except BaseException as exc:
        try:
            for source, target in reversed(done):
                os.replace(target, source)
            journal.unlink(missing_ok=True)
            unfinished.unlink(missing_ok=True)
        except OSError as undo_exc:
            raise RestoreError(f"stopped halfway ({exc}), and could not go back ({undo_exc}). Neuro tries that again when she "
                               f"starts. Her files from before are in {aside}, the others still in {memory_dir}") from exc
        shutil.rmtree(aside, ignore_errors=True)  # only empty folders by now
        if isinstance(exc, OSError):
            raise RestoreError(f"a file could not be moved, so nothing was changed. Is Neuro still open? ({exc})") from exc
        raise
    journal.unlink()


def restore(source: Path, *, config: AppConfig | None = None, root: Path = REPO_ROOT, now: datetime | None = None) -> Path:
    """Replace memory and history with the backup in ``source``; returns the folder with what was there before."""
    config = config if config is not None else load_config(root / DEFAULT_CONFIG_PATH)
    memory_dir, history_dir = root / config.paths.memory_dir, root / DEFAULT_HISTORY_DIR
    if not source.is_dir():
        raise RestoreError(f"there is no backup {source.name}")
    if part := running(memory_dir):
        raise RestoreError(f"Neuro's {part} is running. Quit Neuro first")
    finish_interrupted(root)
    if not source.is_dir():
        raise RestoreError(f"{source.name} was only what the interrupted restore had moved, and is back in place")
    for folder in (memory_dir, history_dir):
        if _drive(folder) != _drive(_work_dir(root)):
            way = ("set memory_dir under [paths] in config.toml to a new folder on the drive of Neuro, and move that folder when it is done"
                   if folder == memory_dir else "make it an ordinary folder of Neuro first")
            raise RestoreError(f"{folder} is on another drive than {_work_dir(root)}, and files cannot be swapped between two drives. "
                               f"Nothing was changed. To restore all the same, {way}")

    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d-%H%M%S")
    stage, aside = _work_dir(root) / f"{STAGE_PREFIX}{stamp}", _work_dir(root) / f"{ASIDE_PREFIX}{stamp}"
    if aside.exists():
        raise RestoreError(f"{aside.name} already exists. Try again in a second")
    stage.mkdir(parents=True)
    try:
        try:
            _stage(source, stage)
        except (OSError, sqlite3.Error, BackupError) as exc:
            raise RestoreError(f"this backup could not be read, so nothing was changed ({exc})") from exc
        memory_dir.mkdir(parents=True, exist_ok=True)
        history_dir.mkdir(parents=True, exist_ok=True)
        (aside / "history").mkdir(parents=True)
        registry = root / "discord_bot" / REGISTRY_FILE
        if (stage / REGISTRY_FILE).exists():
            registry.parent.mkdir(exist_ok=True)
        _swap(stage, aside, memory_dir, history_dir, registry, kept_if_missing(source))
    finally:
        if not (_work_dir(root) / JOURNAL_FILE).exists():  # else what is in there is needed to go back
            shutil.rmtree(stage, ignore_errors=True)
    return aside


def _describe(path: Path) -> str:
    chats = sum(1 for _ in (path / "history").glob("*.jsonl"))
    size = sum(file.stat().st_size for file in path.rglob("*") if file.is_file())
    return f"{path.name}  ({chats} chats, {size / 1_000_000:.1f} MB)"


def main(argv: Sequence[str] | None = None, *, root: Path = REPO_ROOT) -> int:
    parser = argparse.ArgumentParser(prog="python -m core.restore", description="Put a backup of Neuro's memory and chats back.")
    parser.add_argument("name", nargs="?", help="which backup; without it they are listed")
    parser.add_argument("--yes", action="store_true", help="do not ask first")
    args = parser.parse_args(argv)
    config = load_config(root / DEFAULT_CONFIG_PATH)
    found = list_restorable(config, root)
    if args.name is None:
        print("\n".join(["Backups (the times are UTC):", *(f"  {_describe(path)}" for path in found)]) if found else "No backups yet.")
        if found:
            print("\nTo restore one, quit Neuro and run: python -m core.restore <name>")
        return 0
    source = next((path for path in found if path.name == args.name), None)
    if source is None:
        print(f"There is no backup {args.name}. Run python -m core.restore to see them.", file=sys.stderr)
        return 1
    if not args.yes:
        print(f"Restore {_describe(source)}?\nHer memory and your chats go back to that moment. What is there now is kept in backups.")
        try:
            answer = input("Type yes to go on: ")
        except EOFError:
            answer = ""
        if answer.strip().lower() != "yes":
            print("Nothing was changed.")
            return 1
    try:
        aside = restore(source, config=config, root=root)
    except RestoreError as exc:
        print(f"Not restored: {exc}.", file=sys.stderr)
        return 1
    print(f"Restored {source.name}. To undo it: python -m core.restore {aside.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
