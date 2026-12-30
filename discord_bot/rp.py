"""Which Discord thread is which roleplay chat (``/rp``), kept in ``discord_bot/thread_registry.json`` (gitignored).

The file is a JSON object, oldest roleplay first::

    {"<thread id>": {"chat_id": "...", "title": "...", "scenario_preview": "...", "created_at": "<iso8601>"}}
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import time

from core.files import read_if_there, replace_text, while_in_use

log = logging.getLogger("discord_bot")

REGISTRY_PATH = Path(__file__).with_name("thread_registry.json")
TRY_AGAIN_S = 1.0  # after the file was in use; every message in Discord asks, and each try can hold up the event loop for 0.2 s

Entry = dict[str, str]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ThreadRegistry:
    """Read at the start; written on every change. ``path`` None keeps it in memory only (tests).

    A file that is in use can be neither read nor written. That breaks no command, and it is tried again when somebody asks for
    a thread. Nothing is written before it was read: that would lose the roleplays in it.
    """

    def __init__(self, path: Path | None = None, *, clock: Callable[[], datetime] = _utc_now) -> None:
        self.path = path
        self._clock = clock
        self._entries: dict[str, Entry] = {}
        self._read = path is None  # whether what is in the file is in ``_entries``
        self._unsaved = False  # whether there is something in ``_entries`` that is not in the file
        self._failed = ""  # what the last try could not do; said in the log once
        self._next_try = 0.0  # by ``time.monotonic``
        self._sync()

    def _sync(self) -> None:
        """Read the file if that was not possible yet, and write what is not in it."""
        if self.path is None:
            return
        doing = "read"
        try:
            if not self._read:
                self._entries = {**self._load(self.path), **self._entries}  # what was started meanwhile is newer
                self._read = True
            doing = "write"
            if self._unsaved:
                replace_text(self.path, json.dumps(self._entries, ensure_ascii=False, indent=2))
                self._unsaved = False
        except OSError as exc:
            self._next_try = time.monotonic() + TRY_AGAIN_S
            log.log(logging.DEBUG if self._failed == doing else logging.ERROR, "could not %s %s (%s): %s",
                    doing, self.path.name, type(exc).__name__,
                    "its roleplay threads are ignored until that works" if doing == "read" else "tried again later")
            self._failed = doing
            return
        if self._failed:
            self._failed = ""
            log.info("%s is read and written again", self.path.name)

    def _sync_if_needed(self) -> None:
        if (self._unsaved or not self._read) and time.monotonic() >= self._next_try:
            self._sync()

    @staticmethod
    def _load(path: Path) -> dict[str, Entry]:
        """What is in the file. A damaged one is set aside. OSError if it cannot be read, or set aside, now."""
        try:
            if (text := read_if_there(path)) is None:
                return {}
            raw = json.loads(text)
            return {str(thread_id): {**entry, "chat_id": str(entry["chat_id"])} for thread_id, entry in raw.items()}
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            while_in_use(lambda: os.replace(path, path.with_suffix(".json.bad")))  # the next change writes a new file
            log.error("%s is damaged (%s): roleplay threads are ignored; it is kept as .bad", path.name, type(exc).__name__)
            return {}

    def _save(self) -> None:
        self._unsaved = self.path is not None
        self._sync()

    def get(self, thread_id: int | None) -> Entry | None:
        self._sync_if_needed()
        return self._entries.get(str(thread_id))

    def newest_first(self) -> list[tuple[str, Entry]]:
        self._sync_if_needed()
        return list(reversed(self._entries.items()))

    def add(self, thread_id: int, *, chat_id: str, title: str, scenario_preview: str) -> None:
        self._entries[str(thread_id)] = {
            "chat_id": chat_id,
            "title": title,
            "scenario_preview": scenario_preview,
            "created_at": self._clock().isoformat(),
        }
        self._save()

    def rename(self, thread_id: int, title: str) -> None:
        if (entry := self._entries.get(str(thread_id))) is not None:  # else it was ended meanwhile
            entry["title"] = title
            self._save()

    def remove(self, thread_id: int) -> None:
        if self._entries.pop(str(thread_id), None) is not None:
            self._save()
