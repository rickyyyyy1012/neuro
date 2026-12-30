"""Small files that something else may have open: the backup, a sync program, a virus scanner, the other half of Neuro.

On Windows such a file cannot be opened or replaced for a moment: ``PermissionError``. That is not the same as a file that is not
there. Whoever takes it for one starts empty, and what is written next puts the little that is new in the place of all that was
kept. So: tried again for a moment, and then the error is raised. What reads only to show something may still catch it.

The waits are short, because most of this runs on an event loop. All of them together are under 0.2 s.
"""

from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
import time
from typing import TypeVar

IN_USE_WAITS_S = (0.002, 0.005, 0.01, 0.02, 0.05, 0.1)  # before each new try

T = TypeVar("T")


def while_in_use(action: Callable[[], T]) -> T:
    """``action()``, again after a short wait as long as it raises PermissionError. It must be safe to do twice."""
    for wait in IN_USE_WAITS_S:
        try:
            return action()
        except PermissionError:
            time.sleep(wait)
    return action()


def read_if_there(path: Path, *, encoding: str = "utf-8", errors: str = "strict") -> str | None:
    """The text of a file; None if there is none. Any other OSError is raised: the file is there, and it must not be overwritten."""
    try:
        return while_in_use(lambda: path.read_text(encoding=encoding, errors=errors))
    except FileNotFoundError:
        return None


def replace_text(path: Path, text: str) -> None:
    """Write a whole file in one step: a crash leaves the old one or the new one. OSError if it could not be put in its place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    while_in_use(lambda: os.replace(tmp, path))
