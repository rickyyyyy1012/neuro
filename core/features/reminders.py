"""Reminders: what is pending, and when it is due. Used by the Discord bot only (``discord_bot/features/reminders.py``).

The bot is the only writer of ``memory/reminders.json``; the service has no part in this, so there is no ``setup``.
Reminder text is private: it must never be logged.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Any

log = logging.getLogger("discord_bot.reminders")

MIN_DELAY, MAX_DELAY = timedelta(seconds=10), timedelta(days=30)
TEXT_MAX_CHARS = 1500  # leaves room for the mention in a Discord message of 2000
FILE_ATTEMPTS = 5
FILE_RETRY_S = 0.05

_DURATION_RE = re.compile(r"([0-9]{1,9})([smhd])")
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}


class ReminderError(ValueError):
    """The request was refused; the message is meant for the user."""


def parse_duration(text: str) -> timedelta:
    """``10m`` -> ten minutes. Units: s, m, h, d."""
    match = _DURATION_RE.fullmatch(text.strip().lower())
    if match is None:
        raise ReminderError("Give the time as a number with s, m, h or d, like `10m` or `2h`.")
    delay = timedelta(**{_UNITS[match[2]]: int(match[1])})
    if not MIN_DELAY <= delay <= MAX_DELAY:
        raise ReminderError("The time must be between 10 seconds and 30 days.")
    return delay


@dataclass(frozen=True, slots=True)
class Reminder:
    id: int
    user_id: int
    channel_id: int
    due: datetime  # UTC. For a private one whose direct message was refused: when to try again
    text: str
    private: bool = False  # a direct message; whoever shows it elsewhere must leave the text out
    dm_refusals: int = 0  # how often Discord refused that direct message


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _decode(raw: bytes) -> tuple[int, dict[int, Reminder]]:
    """Raises ValueError, KeyError, TypeError or AttributeError for anything we did not write."""
    data = json.loads(raw)
    found: dict[int, Reminder] = {}
    for item in data["reminders"]:
        due = datetime.fromisoformat(item["due"])
        if due.tzinfo is None:
            raise ValueError("due time without a time zone")
        reminder = Reminder(
            int(item["id"]), int(item["user_id"]), int(item["channel_id"]), due, str(item["text"]),
            private=bool(item.get("private", False)), dm_refusals=int(item.get("dm_refusals", 0)),  # not in older files
        )
        found[reminder.id] = reminder
    return max(int(data["next_id"]), max(found, default=0) + 1), found


def read_pending(path: Path) -> list[Reminder]:
    """What is pending, the next one first, for anyone but the bot. Changes nothing; empty if the file cannot be read."""
    try:
        _, found = _decode(path.read_bytes())
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        return []
    return sorted(found.values(), key=lambda r: (r.due, r.id))


class ReminderStore:
    def __init__(
        self,
        path: Path,
        max_per_user: int,
        *,
        clock: Callable[[], datetime] = _utc_now,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.path, self.max_per_user = path, max_per_user
        self._clock, self._sleep = clock, sleep
        self._unsaved = False
        self._next_id, self._pending = self._load()

    def _retry(self, action: Callable[[], Any]) -> Any:
        """On Windows a file that is being copied (the backup) cannot be replaced for a moment."""
        for _ in range(FILE_ATTEMPTS - 1):
            try:
                return action()
            except PermissionError:
                self._sleep(FILE_RETRY_S)
        return action()

    def _load(self) -> tuple[int, dict[int, Reminder]]:
        """A file that cannot be read at all raises OSError: starting empty would overwrite it later."""
        try:
            raw = self._retry(self.path.read_bytes)
        except FileNotFoundError:
            return 1, {}
        try:
            return _decode(raw)
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError) as exc:
            aside = self.path.with_name(f"{self.path.stem}.corrupt-{self._clock():%Y%m%d-%H%M%S-%f}.json")
            self._retry(lambda: os.replace(self.path, aside))
            log.error("%s is damaged (%s): kept as %s, starting empty", self.path.name, type(exc).__name__, aside.name)
            return 1, {}

    def _save(self) -> None:
        items = [{**asdict(r), "due": r.due.isoformat()} for r in self._pending.values()]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        text = json.dumps({"next_id": self._next_id, "reminders": items}, ensure_ascii=False, indent=1)
        tmp.write_text(text, encoding="utf-8")
        self._retry(lambda: os.replace(tmp, self.path))
        self._unsaved = False

    def add(
        self, user_id: int, channel_id: int, delay: timedelta, text: str, *, private: bool = False
    ) -> Reminder:
        """Raises ReminderError if refused, and OSError if it could not be saved (it is not pending then)."""
        text = text.strip()
        if not text:
            raise ReminderError("What should I remind you of?")
        if len(text) > TEXT_MAX_CHARS:
            raise ReminderError(f"That text is too long: {TEXT_MAX_CHARS} characters at most.")
        if len(self.for_user(user_id)) >= self.max_per_user:
            raise ReminderError(f"You already have {self.max_per_user} reminders, the most I keep for one person.")
        due = self._clock().astimezone(timezone.utc) + delay
        reminder = Reminder(self._next_id, user_id, channel_id, due, text, private)
        self._pending[reminder.id] = reminder
        self._next_id += 1
        try:
            self._save()
        except OSError:
            del self._pending[reminder.id]
            raise
        return reminder

    def for_user(self, user_id: int) -> list[Reminder]:
        """This user's reminders, the next one first."""
        return sorted((r for r in self._pending.values() if r.user_id == user_id), key=lambda r: (r.due, r.id))

    def due(self) -> list[Reminder]:
        now = self._clock()
        return sorted((r for r in self._pending.values() if r.due <= now), key=lambda r: (r.due, r.id))

    def remove(self, reminder_id: int, user_id: int) -> bool:
        """False if this user has no such reminder.

        It is gone from memory even if the file cannot be written: a posted reminder must not be posted again
        every few seconds. ``flush`` writes the file later.
        """
        reminder = self._pending.get(reminder_id)
        if reminder is None or reminder.user_id != user_id:
            return False
        del self._pending[reminder_id]
        self._unsaved = True
        self.flush()
        return True

    def refused(self, reminder_id: int, delay: timedelta) -> None:
        """Its direct message was refused: count that, and make it due again after ``delay``.

        Like ``remove`` it holds in memory even if the file cannot be written. Does nothing if it was cancelled meanwhile.
        """
        reminder = self._pending.get(reminder_id)
        if reminder is None:
            return
        due = self._clock().astimezone(timezone.utc) + delay
        self._pending[reminder_id] = replace(reminder, due=due, dm_refusals=reminder.dm_refusals + 1)
        self._unsaved = True
        self.flush()

    def flush(self) -> None:
        """Write what an earlier ``remove`` or ``refused`` could not."""
        if not self._unsaved:
            return
        try:
            self._save()
        except OSError as exc:
            log.error("could not write %s (%s), trying again later", self.path.name, type(exc).__name__)
