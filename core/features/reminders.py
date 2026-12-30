"""Reminders: what is pending, and when it is due. The Discord bot posts them (``discord_bot/features/reminders.py``).

The bot is the only writer of ``memory/reminders.json``: its ``ReminderStore`` holds everything in memory. The service, where
Neuro sets a reminder by herself (``core/tools.py``), hands it over instead: ``hand_over`` writes one file into
``memory/reminders_inbox/``, and the bot takes it into its store with ``ReminderStore.take_inbox``. A file there with ``"cancel": true``
takes the reminder with the same user, time and text back (``cancel``); of a repeating one, the same user, rhythm and text.

A repeating reminder is one entry: ``due`` is always the next time by its rhythm. When that comes, ``ReminderStore.begin`` moves ``due``
on and notes what has to be posted in ``owed``, in one write before the post; ``done`` clears ``owed`` after it. So a crash in between
loses nothing: it is posted at the next start. If it was posted just before the crash, Discord drops the second one for some minutes
(the ``nonce``); after that it would come twice, which is better than not at all. If several times were missed, only the last is owed.

A file is deleted only after its reminder was saved, so a crash loses nothing. ``taken`` in ``reminders.json`` names the files
that were saved but may still be there, so one that could not be deleted is not taken twice, not even after its
reminder was posted. A request to cancel is in there too: a second time it would cancel what was set again since.

An entry of ``reminders.json`` that cannot be read costs only itself: the rest is kept, and so is a copy of the damaged file.

There is no ``setup``: this is not a feature of the service. Reminder text is private: it must never be logged.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import time
from typing import Any, NamedTuple
import uuid

from core.when import Repeat, parse_due, parse_repeat

log = logging.getLogger("discord_bot.reminders")

MIN_DELAY, MAX_DELAY = timedelta(seconds=10), timedelta(days=366)
MIN_REPEAT = timedelta(minutes=15)
TEXT_MAX_CHARS = 1500  # leaves room for the mention in a Discord message of 2000
FILE_ATTEMPTS = 5
FILE_RETRY_S = 0.05
STORE_NAME = "reminders.json"
INBOX_DIR = "reminders_inbox"
MAIN_CHANNEL = 0  # as channel_id in the inbox: the bot's main channel, which the service does not know

TIMES = "10m, 2h, 18:30, tomorrow 9:00, friday 18:00 or 2026-12-28 09:00"  # what ``due_at`` understands, in words
RHYTHMS = "every day at 9:00, every weekday 8:30, every monday and thursday 18:00, every 2 hours or every month on the 1st at 10:00"
ONCE = ("", "no", "none", "never", "once", "false", "null")  # what the model puts into ``repeat`` instead of leaving it out


class ReminderError(ValueError):
    """The request was refused; the message is meant for the user."""


def due_at(when: str, now: datetime) -> datetime:
    """``10m``, ``18:30``, ``tomorrow 9:00`` ... -> the time in UTC (``core.when.parse_due``)."""
    due = parse_due(when, now)
    if due is None:
        raise ReminderError(f"I don't understand that time. Give it like {TIMES}. Or again and again: {RHYTHMS}.")
    if due < now:
        raise ReminderError("That time has passed already.")
    if not MIN_DELAY <= due - now <= MAX_DELAY:
        raise ReminderError("The time must be between 10 seconds and a year from now.")
    return due


def schedule(when: str, now: datetime, repeat: str = "") -> tuple[datetime, Repeat | None]:
    """The first time, and the rhythm if it is a repeating one. That may be in ``when`` ("every day at 9"), or apart in ``repeat``."""
    found = parse_repeat(when, now)
    if found is None:
        if repeat.strip(" .").lower() in ONCE:
            return due_at(when, now), None
        found = parse_repeat(repeat, now, start=when)
    if found is None:
        raise ReminderError(f"I don't understand when that should repeat. Possible is: {RHYTHMS}.")
    rhythm, due = found
    if rhythm.minutes and timedelta(minutes=rhythm.minutes) < MIN_REPEAT:
        raise ReminderError("That is too often: every 15 minutes is the most.")
    return due, rhythm


@dataclass(frozen=True, slots=True)
class Reminder:
    id: int
    user_id: int
    channel_id: int
    due: datetime  # UTC. For a private one whose direct message was refused: when to try again
    text: str
    private: bool = False  # a direct message; whoever shows it elsewhere must leave the text out
    dm_refusals: int = 0  # how often Discord refused that direct message
    repeat: Repeat | None = None  # it comes again and again, and ``due`` is only ever moved along this rhythm
    owed: datetime | None = None  # a repeating one that has come but is not posted yet: since when, or when to try again


_DAMAGED = (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError)  # what decoding may raise


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _clean_text(text: str) -> str:
    text = text.strip()
    if not text:
        raise ReminderError("What should I remind you of?")
    if len(text) > TEXT_MAX_CHARS:
        raise ReminderError(f"That text is too long: {TEXT_MAX_CHARS} characters at most.")
    return text


def _too_many(max_per_user: int) -> ReminderError:
    return ReminderError(f"You already have {max_per_user} reminders, the most I keep for one person.")


def _by_due(reminders: Iterable[Reminder]) -> list[Reminder]:
    return sorted(reminders, key=lambda r: (r.due, r.id))


def _to_item(reminder: Reminder) -> dict[str, Any]:
    return {
        **asdict(reminder), "due": reminder.due.isoformat(), "repeat": str(reminder.repeat or ""),
        "owed": reminder.owed.isoformat() if reminder.owed else None,
    }


def _time(text: str) -> datetime:
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError("a time without a time zone")
    return moment


def _rhythm(words: str) -> Repeat:
    if (found := parse_repeat(words, _utc_now())) is None:
        raise ValueError("no such rhythm")
    return found[0]


def _from_item(item: dict[str, Any]) -> Reminder:
    due = _time(item["due"])
    return Reminder(
        int(item["id"]), int(item["user_id"]), int(item["channel_id"]), due, str(item["text"]),
        private=bool(item.get("private", False)), dm_refusals=int(item.get("dm_refusals", 0)),  # not in older files
        repeat=_rhythm(item["repeat"]) if item.get("repeat") else None, owed=_time(item["owed"]) if item.get("owed") else None,
    )


class _Saved(NamedTuple):
    next_id: int
    pending: dict[int, Reminder]
    taken: set[str]  # the inbox files that are in ``pending`` already
    lost: int = 0  # how many entries could not be read


def _decode(raw: bytes) -> _Saved:
    """What can be read of the file. Raises one of ``_DAMAGED`` if that is nothing at all."""
    data = json.loads(raw)
    items, names = data["reminders"], data.get("taken", [])  # not in older files
    if not isinstance(items, list):
        raise ValueError("no list of reminders")
    found: dict[int, Reminder] = {}
    lost = 0
    for item in items:
        try:
            reminder = _from_item(item)
        except _DAMAGED:
            lost += 1
        else:
            found[reminder.id] = reminder
    try:
        next_id = int(data["next_id"])
    except _DAMAGED:
        next_id, lost = 1, lost + 1
    taken = {str(name) for name in names} if isinstance(names, list) else set()
    return _Saved(max(next_id, max(found, default=0) + 1), found, taken, lost)


def _write(path: Path, text: str) -> None:
    """Onto the disk before it gets its name: else a power cut could leave an empty file."""
    with path.open("w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())


# --------------------------------------------------------------------- inbox


def _inbox_names(inbox: Path) -> list[str]:
    """The requests in the inbox, oldest first. Raises OSError if the folder cannot be read."""
    try:
        return sorted(name for name in os.listdir(inbox) if name.endswith(".json"))
    except FileNotFoundError:
        return []


def _decode_request(raw: bytes) -> tuple[Reminder, bool]:
    """A reminder, and whether it is to be cancelled. Raises one of ``_DAMAGED``.

    The bot must be able to save and post whatever gets through.
    """
    item = json.loads(raw)
    reminder = _from_item(item)
    if reminder.user_id <= 0 or reminder.channel_id < 0:
        raise ValueError("no such user or channel")
    _clean_text(reminder.text).encode("utf-8")
    return replace(reminder, due=reminder.due.astimezone(timezone.utc), dm_refusals=0, owed=None), item.get("cancel") is True


def _same(reminder: Reminder) -> tuple[int, datetime | Repeat, str]:
    """What stays the same when a reminder gets its id, or comes again: a request to cancel one can be older than that."""
    return reminder.user_id, reminder.repeat or reminder.due, reminder.text


def pending_for(memory_dir: Path, user_id: int) -> list[Reminder]:
    """This user's reminders for anyone but the bot, those in the inbox included (they have the id 0), the next one first."""
    waiting: dict[str, Reminder] = {}
    cancelled: dict[tuple[int, datetime | Repeat, str], str] = {}  # -> the newest request to cancel it
    inbox = memory_dir / INBOX_DIR
    try:
        for name in _inbox_names(inbox):  # before the store: one that moves over meanwhile must not be missed
            try:
                request, cancel_it = _decode_request((inbox / name).read_bytes())
            except (OSError, *_DAMAGED):
                continue  # taken a moment ago, or damaged: the bot sees to that
            if cancel_it:
                cancelled[_same(request)] = name
            else:
                waiting[name] = request
    except OSError:
        pass
    try:
        _, saved, taken, _ = _decode((memory_dir / STORE_NAME).read_bytes())
    except (OSError, *_DAMAGED):
        saved, taken = {}, set()
    found = [reminder for reminder in saved.values() if cancelled.get(_same(reminder), "") in {"", *taken}]
    found += [reminder for name, reminder in waiting.items() if name not in taken and name > cancelled.get(_same(reminder), "")]
    return _by_due(reminder for reminder in found if reminder.user_id == user_id)


def hand_over(
    memory_dir: Path, user_id: int, channel_id: int, due: datetime, text: str, *, private: bool, max_per_user: int,
    repeat: Repeat | None = None,
) -> None:
    """Leave a reminder for the bot to take. ``channel_id`` may be ``MAIN_CHANNEL``.

    Raises ReminderError if refused, and OSError if it could not be written.
    """
    text = _clean_text(text)
    if len(pending_for(memory_dir, user_id)) >= max_per_user:
        raise _too_many(max_per_user)
    _leave(memory_dir, _to_item(Reminder(0, user_id, channel_id, due.astimezone(timezone.utc), text, private, repeat=repeat)))


def cancel(memory_dir: Path, reminder: Reminder) -> None:
    """Have the bot drop a reminder of ``pending_for``. Raises OSError if that could not be written."""
    _leave(memory_dir, {**_to_item(reminder), "cancel": True})


_last_stamp = 0


def _stamp() -> int:
    """The time, but always later than the last one: what is set again right after it was cancelled must sort after that."""
    global _last_stamp
    _last_stamp = max(time.time_ns(), _last_stamp + 1)
    return _last_stamp


def _leave(memory_dir: Path, item: dict[str, Any]) -> None:
    inbox = memory_dir / INBOX_DIR
    inbox.mkdir(parents=True, exist_ok=True)
    path = inbox / f"{_stamp()}-{uuid.uuid4().hex}.json"  # sorts by age, and is never used again
    tmp = path.with_suffix(".tmp")
    try:
        _write(tmp, json.dumps(item, ensure_ascii=False))
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


# --------------------------------------------------------------------- store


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
        self.inbox = path.parent / INBOX_DIR
        self._next_id, self._pending, self._taken, lost = self._load()
        if lost:
            self._unsaved = True
            self.flush()  # if that fails, the damaged file is still there, and it is read again at the next start

    def _retry(self, action: Callable[[], Any]) -> Any:
        """On Windows a file that is being copied (the backup) cannot be replaced for a moment."""
        for _ in range(FILE_ATTEMPTS - 1):
            try:
                return action()
            except PermissionError:
                self._sleep(FILE_RETRY_S)
        return action()

    def _load(self) -> _Saved:
        """A file that cannot be read at all raises OSError: starting empty would overwrite it later."""
        try:
            raw = self._retry(self.path.read_bytes)
        except FileNotFoundError:
            return _Saved(1, {}, set())
        aside = self.path.with_name(f"{self.path.stem}.corrupt-{self._clock():%Y%m%d-%H%M%S-%f}.json")
        try:
            saved = _decode(raw)
        except _DAMAGED as exc:
            self._retry(lambda: os.replace(self.path, aside))
            log.error("%s is damaged (%s): kept as %s, starting empty", self.path.name, type(exc).__name__, aside.name)
            return _Saved(1, {}, set())
        if saved.lost:
            self._retry(lambda: aside.write_bytes(raw))  # before anything is written over the damaged one
            log.error("%s is damaged: %d entries cannot be read, %d are kept. The file as it was is %s",
                      self.path.name, saved.lost, len(saved.pending), aside.name)
        return saved

    def _save(self) -> None:
        items = [_to_item(r) for r in self._pending.values()]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        data = {"next_id": self._next_id, "taken": sorted(self._taken), "reminders": items}
        text = json.dumps(data, ensure_ascii=False, indent=1)
        _write(tmp, text)
        self._retry(lambda: os.replace(tmp, self.path))
        self._unsaved = False

    def add(
        self, user_id: int, channel_id: int, when: timedelta | str, text: str, *, private: bool = False
    ) -> Reminder:
        """``when``: how long from now, or in words (``schedule``). Raises ReminderError if refused, and OSError if it could not be saved (it is not pending then)."""
        text = _clean_text(text)
        if len(self.for_user(user_id)) >= self.max_per_user:
            raise _too_many(self.max_per_user)
        now = self._clock().astimezone(timezone.utc)
        due, repeat = schedule(when, now) if isinstance(when, str) else (now + when, None)
        reminder = Reminder(self._next_id, user_id, channel_id, due, text, private, repeat=repeat)
        self._pending[reminder.id] = reminder
        self._next_id += 1
        try:
            self._save()
        except OSError:
            del self._pending[reminder.id]
            raise
        return reminder

    def take_inbox(self, main_channel_id: int) -> None:
        """Take over what the service left in the inbox. Never raises: what cannot be taken now stays there for later.

        Someone who has too many reminders was already told that this one is set, so it waits for room, or until it is due.
        """
        try:
            names = _inbox_names(self.inbox)
        except OSError as exc:
            log.warning("cannot read the reminder inbox (%s)", type(exc).__name__)
            return
        self._taken.intersection_update(names)
        requests: dict[str, tuple[Reminder, bool]] = {}
        for name in names:
            try:
                requests[name] = _decode_request((self.inbox / name).read_bytes())
            except _DAMAGED as exc:
                log.error("%s in the reminder inbox is damaged (%s): set aside", name, type(exc).__name__)
                self._set_aside(self.inbox / name)
            except OSError as exc:
                log.warning("%s in the reminder inbox has to wait (%s)", name, type(exc).__name__)
        cancelled = {_same(request): name for name, (request, cancel_it) in requests.items() if cancel_it}
        for name, (request, cancel_it) in requests.items():
            if cancel_it:
                if name not in self._taken:  # once: what was set again after it stays
                    self._taken.add(name)
                    for reminder in [r for r in self._pending.values() if _same(r) == _same(request)]:
                        del self._pending[reminder.id]
                    self._unsaved = True
                    self.flush()
                if self._unsaved:
                    continue  # until the file is written, a restart would bring the reminder back
            elif name < cancelled.get(_same(request), ""):  # it was cancelled before it got here
                self._taken.add(name)
            elif name not in self._taken:
                if len(self.for_user(request.user_id)) >= self.max_per_user and request.due > self._clock():
                    continue
                if not self._admit(name, request, main_channel_id):
                    return
            try:
                (self.inbox / name).unlink()
            except OSError as exc:
                log.warning("%s in the reminder inbox has to wait (%s)", name, type(exc).__name__)

    def _admit(self, name: str, request: Reminder, main_channel_id: int) -> bool:
        """False if it could not be saved: it is not pending then, and the others would fail as well."""
        reminder = replace(request, id=self._next_id, channel_id=request.channel_id or main_channel_id)
        self._pending[reminder.id] = reminder
        self._taken.add(name)
        self._next_id += 1
        try:
            self._save()
        except OSError as exc:
            del self._pending[reminder.id]
            self._taken.discard(name)
            log.error("could not write %s (%s), trying again later", self.path.name, type(exc).__name__)
            return False
        return True

    @staticmethod
    def _set_aside(path: Path) -> None:
        try:
            os.replace(path, path.with_suffix(".damaged"))
        except OSError as exc:
            log.warning("%s could not be set aside (%s)", path.name, type(exc).__name__)

    def for_user(self, user_id: int) -> list[Reminder]:
        """This user's reminders, the next one first."""
        return _by_due(r for r in self._pending.values() if r.user_id == user_id)

    def now(self) -> datetime:
        return self._clock()

    def due(self) -> list[Reminder]:
        now = self._clock()
        return _by_due(r for r in self._pending.values() if r.due <= now or (r.owed and r.owed <= now))

    def begin(self, reminder_id: int) -> Reminder | None:
        """Call it before a due reminder is posted: a repeating one moves on to its next time, and owes this one until ``done``.

        None if it was cancelled meanwhile. Like ``remove`` it holds in memory even if the file cannot be written.
        """
        reminder = self._pending.get(reminder_id)
        now = self._clock().astimezone(timezone.utc)
        if reminder is None or reminder.repeat is None or reminder.due > now:
            return reminder
        last, following = reminder.repeat.last_and_next(reminder.due, now)
        self._pending[reminder_id] = reminder = replace(reminder, due=following, owed=last)
        self._unsaved = True
        self.flush()
        return reminder

    def done(self, reminder_id: int) -> None:
        """It was posted, or this one cannot be. A repeating one stays, for its next time."""
        reminder = self._pending.get(reminder_id)
        if reminder is None:
            return
        if reminder.repeat is None:
            del self._pending[reminder_id]
        else:
            self._pending[reminder_id] = replace(reminder, owed=None, dm_refusals=0)
        self._unsaved = True
        self.flush()

    def remove(self, reminder_id: int, user_id: int) -> bool:
        """The whole series of a repeating one. False if this user has no such reminder.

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
        again = self._clock().astimezone(timezone.utc) + delay
        moved = {"owed" if reminder.repeat else "due": again}
        self._pending[reminder_id] = replace(reminder, **moved, dm_refusals=reminder.dm_refusals + 1)
        self._unsaved = True
        self.flush()

    def flush(self) -> None:
        """Write what an earlier change could not."""
        if not self._unsaved:
            return
        try:
            self._save()
        except OSError as exc:
            log.error("could not write %s (%s), trying again later", self.path.name, type(exc).__name__)
