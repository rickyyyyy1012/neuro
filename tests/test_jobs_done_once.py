"""Jobs that must not be done a second time, or not at all: a cancel request, the daily brief, and notes with the memory switched off."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from core import files
from core.config import AppConfig, BriefSection, DiscordSection
from core.features import episodes, reminders
from core.features._registry import FeatureContext
from core.features.daily_brief import DailyBrief
from core.features.reminders import ReminderStore, cancel, hand_over, pending_for
from core.history import ChatHistory
from core.memory import MemoryStore

USER = 7
START = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)
MINUTE, HOUR = timedelta(minutes=1), timedelta(hours=1)


# --------------------------------------------------------- a cancel request


class Box:
    """The service's side (the inbox) and the bot's (the store) of one memory folder."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.dir, self.patch = tmp_path, monkeypatch
        self.stuck = False  # whether a request can not be deleted
        unlink = Path.unlink

        def refuse(path: Path, *args: Any, **kwargs: Any) -> None:
            if self.stuck and path.parent.name == reminders.INBOX_DIR:
                raise PermissionError(13, "in use")
            unlink(path, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", refuse)
        self.start()

    def start(self) -> None:
        self.store = ReminderStore(self.dir / "reminders.json", 50, clock=lambda: START, sleep=lambda _s: None)

    def set(self) -> None:
        hand_over(self.dir, USER, 42, START + HOUR, "tea", private=False, max_per_user=50)

    def seen(self) -> list[str]:
        return [reminder.text for reminder in pending_for(self.dir, USER)]

    def has(self) -> list[str]:
        self.store.take_inbox(42)
        return [reminder.text for reminder in self.store.for_user(USER)]


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Box:
    return Box(tmp_path, monkeypatch)


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("by_the_bot", [False, True])
def test_a_request_that_could_not_be_deleted_cancels_only_once(box: Box, restart: bool, by_the_bot: bool) -> None:
    box.set()
    assert box.has() == ["tea"]
    box.stuck = True
    cancel(box.dir, pending_for(box.dir, USER)[0])
    assert box.has() == [] == box.seen()
    if by_the_bot:
        box.store.add(USER, 42, HOUR, "tea")
    else:
        box.set()
    assert box.seen() == ["tea"]
    if restart:
        box.start()
    assert box.has() == ["tea"] == box.has() and box.seen() == ["tea"]
    box.stuck = False
    assert box.has() == ["tea"] and list((box.dir / reminders.INBOX_DIR).iterdir()) == []
    cancel(box.dir, pending_for(box.dir, USER)[0])
    assert box.has() == [] == box.seen()


def test_one_that_could_not_be_saved_cancels_only_once(box: Box) -> None:
    box.set()
    assert box.has() == ["tea"]
    cancel(box.dir, pending_for(box.dir, USER)[0])
    with box.patch.context() as patch:
        def full(*_args: Any) -> None:
            raise OSError(28, "disk full")
        patch.setattr(reminders, "_write", full)
        assert box.has() == []
    box.store.add(USER, 42, HOUR, "tea")  # set again before the inbox is looked at again
    assert box.has() == ["tea"]
    box.start()
    assert box.has() == ["tea"] == box.seen()


# ----------------------------------------------------------- the daily brief


# ------------------------------------------------------- the memory is off
