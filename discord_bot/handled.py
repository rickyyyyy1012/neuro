"""Up to which message of the owner each channel is dealt with, so that the bot finds what it missed while it was away.

What stands last in a channel does not tell: a reminder, the daily brief or a late answer may come after a message that nobody
has read. Only ids are kept, in a small file that the bot alone writes. Without the file (or a readable one) nothing is known.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

log = logging.getLogger("discord_bot")

HANDLED_NAME = "discord_handled.json"  # in the memory folder


class Handled:
    """Read once, at the start; written on every change. ``path`` None keeps it in memory only (tests)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self._last: dict[str, int] = self._load()

    def _load(self) -> dict[str, int]:
        if self.path is None:
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return {str(int(channel_id)): int(message_id) for channel_id, message_id in raw.items()}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, TypeError, AttributeError) as exc:  # not worth keeping: the next answer writes it anew
            log.warning("could not read %s (%s)", self.path.name, type(exc).__name__)
            return {}

    def get(self, channel_id: int) -> int | None:
        return self._last.get(str(channel_id))

    def mark(self, channel_id: int, message_id: int) -> None:
        """Everything up to this message is dealt with. It never goes back. A failure to write costs a log line only."""
        if message_id <= self._last.get(str(channel_id), 0):
            return
        self._last[str(channel_id)] = message_id
        if self.path is None:
            return
        tmp = self.path.with_suffix(".json.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(self._last), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:  # for example while the file is being copied: the next one writes all of them
            log.warning("could not write %s (%s)", self.path.name, type(exc).__name__)
