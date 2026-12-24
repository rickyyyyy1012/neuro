"""The owner's notes on how Neuro should behave: ``<memory_dir>/persona_notes.md``, one ``- line`` per note.

The Discord bot writes them (``/note add | remove``, ``discord_bot/features/misc_cmds.py``) and the brain reads them into the
prompt, so there is no ``setup``. They may also be edited by hand; a line without the dash counts as a note too.
"""

from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
import time
from typing import Any

from core.features.reminders import FILE_ATTEMPTS, FILE_RETRY_S
from core.history import one_line

NOTES_NAME = "persona_notes.md"
MAX_NOTES = 40
NOTE_MAX_CHARS = 200


class NoteError(ValueError):
    """The request was refused; the message is meant for the user."""


def retry_in_use(action: Callable[[], Any], sleep: Callable[[float], None] = time.sleep) -> Any:
    """On Windows a file that is open elsewhere (the brain, the backup) cannot be replaced for a moment."""
    for _ in range(FILE_ATTEMPTS - 1):
        try:
            return action()
        except PermissionError:
            sleep(FILE_RETRY_S)
    return action()


def load_notes(memory_dir: Path | str) -> list[str]:
    """The newest ``MAX_NOTES`` notes, oldest first. A missing file is no notes; OSError or UnicodeError if unreadable."""
    try:
        text = (Path(memory_dir) / NOTES_NAME).read_text(encoding="utf-8-sig")  # Notepad may add a BOM
    except FileNotFoundError:
        return []
    lines = (line.strip() for line in text.splitlines())
    return [line.removeprefix("- ").strip() for line in lines if line not in ("", "-")][-MAX_NOTES:]


def read_notes(memory_dir: Path | str) -> list[str]:
    """Like ``load_notes``, but a file that cannot be read is no notes."""
    try:
        return load_notes(memory_dir)
    except (OSError, UnicodeError):
        return []


def notes_block(memory_dir: Path | str) -> str:
    """The notes for the prompt, "" if there are none. Lines that were made too long by hand are cut."""
    return "\n".join(f"- {one_line(note, NOTE_MAX_CHARS)}" for note in read_notes(memory_dir))


def _save(memory_dir: Path | str, notes: list[str], sleep: Callable[[float], None]) -> None:
    path = Path(memory_dir) / NOTES_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("".join(f"- {line}\n" for line in notes), encoding="utf-8")
    retry_in_use(lambda: os.replace(tmp, path), sleep)


def add_note(memory_dir: Path | str, text: str, *, sleep: Callable[[float], None] = time.sleep) -> tuple[int, int]:
    """Add a note; returns how many there are now, and how many old ones were dropped for it.

    Raises NoteError if refused, also when the existing file cannot be read (it is left alone then), and OSError if
    the file could not be written.
    """
    note = " ".join(text.split())
    if not note:
        raise NoteError("What should I note?")
    if len(note) > NOTE_MAX_CHARS:
        raise NoteError(f"That note is too long: {NOTE_MAX_CHARS} characters at most, this one has {len(note)}.")
    try:
        notes = retry_in_use(lambda: load_notes(memory_dir), sleep)
    except (OSError, UnicodeError) as exc:
        raise NoteError(f"I can't read `{NOTES_NAME}`, so I left it as it is and did not add the note.") from exc
    notes.append(note)
    kept = notes[-MAX_NOTES:]
    _save(memory_dir, kept, sleep)
    return len(kept), len(notes) - len(kept)


def remove_note(memory_dir: Path | str, number: int, *, sleep: Callable[[float], None] = time.sleep) -> tuple[str, int]:
    """Remove the note with this number in ``load_notes``, from 1; returns its text and how many are left.

    Raises like ``add_note``.
    """
    try:
        notes = retry_in_use(lambda: load_notes(memory_dir), sleep)
    except (OSError, UnicodeError) as exc:
        raise NoteError(f"I can't read `{NOTES_NAME}`, so I left it as it is and did not remove the note.") from exc
    if not 1 <= number <= len(notes):
        raise NoteError(f"There is no note {number}. `/note list` shows the numbers.")
    removed = notes.pop(number - 1)
    _save(memory_dir, notes, sleep)
    return removed, len(notes)
