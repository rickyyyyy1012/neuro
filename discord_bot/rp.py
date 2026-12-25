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

log = logging.getLogger("discord_bot")

REGISTRY_PATH = Path(__file__).with_name("thread_registry.json")

Entry = dict[str, str]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ThreadRegistry:
    """Read once, at the start; written on every change. ``path`` None keeps it in memory only (tests)."""

    def __init__(self, path: Path | None = None, *, clock: Callable[[], datetime] = _utc_now) -> None:
        self.path = path
        self._clock = clock
        self._entries: dict[str, Entry] = self._load()

    def _load(self) -> dict[str, Entry]:
        if self.path is None or not self.path.exists():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return {str(thread_id): {**entry, "chat_id": str(entry["chat_id"])} for thread_id, entry in raw.items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            log.error("could not read %s (%s): roleplay threads are ignored; it is kept as .bad",
                      self.path.name, type(exc).__name__)
            try:
                os.replace(self.path, self.path.with_suffix(".json.bad"))  # the next change writes a new file
            except OSError:
                pass
            return {}

    def _save(self) -> None:
        if self.path is None:
            return
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._entries, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def get(self, thread_id: int | None) -> Entry | None:
        return self._entries.get(str(thread_id))

    def newest_first(self) -> list[tuple[str, Entry]]:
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
