"""Times from before the clocks changed, in what the features show and in what they sort by day.

``datetime.now().astimezone()`` only knows the offset of today: with it, 0:30 of the day before the change becomes 23:30 of the day before that.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import time
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from core.config import AppConfig, BriefSection, DiscordSection
from core.features import daily_brief, reflection
from core.features._registry import FeatureContext
from core.features._retry import latest_night
from core.features.brain_ui import BrainUI
from core.features.diary import messages_of
from core.features.episodes import Exchange, _line, build_input
from core.features.reminders import ReminderStore
from core.history import ChatHistory, zone_of
from ui.history import human_time

HOUR = timedelta(hours=1)
WINTER = datetime(2026, 10, 25, 20, 0, tzinfo=timezone.utc)  # 21:00 in Berlin, where it was still summer time until 3:00
BEFORE = datetime(2026, 10, 23, 22, 30, tzinfo=timezone.utc)  # Saturday 0:30


@pytest.fixture
def now() -> Iterator[datetime]:
    if not hasattr(time, "tzset"):
        pytest.skip("Windows has no way to set the zone for a test")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("TZ", "Europe/Berlin")
        time.tzset()
        yield WINTER.astimezone()  # as the service makes it: a bare offset
    time.tzset()


def said(tmp_path: Path, *moments: datetime) -> ChatHistory:
    at = [moments[0]]
    history = ChatHistory(tmp_path / "history", clock=lambda: at[0])
    chat = history.create_chat("Companion")
    for moment in moments:
        at[0] = moment
        history.append(chat, "user", "hello")
    return history


def test_an_episode_is_dated_as_it_was_then(now: datetime) -> None:
    assert "e1 | Saturday 2026-10-24 00:30" in build_input([Exchange(0, "chat", BEFORE, "hello", "hi")], [], [], now)
    assert _line({"start": BEFORE.isoformat(), "points": ["They talked."]}, set(), now) == "- yesterday, 00:30: They talked."


def test_a_reflection_quotes_the_time_of_then(now: datetime) -> None:
    assert reflection._when(BEFORE.isoformat(), now) == "2026-10-24 00:30"  # noqa: SLF001


def test_the_diary_of_the_night_of_a_change_has_the_whole_day(now: datetime, tmp_path: Path) -> None:
    """A day begins at 4:00, and at 3:30 the one before still goes on."""
    summer = timezone(2 * HOUR)
    history = said(tmp_path, datetime(2026, 10, 24, 3, 30, tzinfo=summer), datetime(2026, 10, 24, 4, 30, tzinfo=summer))
    night = datetime(2026, 10, 25, 2, 30, tzinfo=timezone.utc).astimezone()
    assert [message.line[:5] for message in messages_of(history, night)] == ["04:30"]


async def test_the_brief_after_a_change_tells_of_the_whole_day_before(now: datetime, tmp_path: Path) -> None:
    prompts: list[str] = []

    class Model:
        async def generate_text(self, _system: str, contents: Any, **_kw: Any) -> Any:
            prompts.append(contents[0]["parts"][0]["text"])
            raise RuntimeError("enough")

    context = FeatureContext(
        AppConfig(brief=BriefSection(enabled=True), discord=DiscordSection(owner_user_id=7)), Model(),
        said(tmp_path, datetime(2026, 10, 24, 5, 30, tzinfo=timezone(2 * HOUR))), memory_dir=tmp_path / "memory", logs_dir=tmp_path / "logs")
    with pytest.raises(RuntimeError):
        await daily_brief.DailyBrief(context)._yesterday(now)  # noqa: SLF001
    assert "Yesterday was Saturday, 2026-10-24." in prompts[0] and "05:30 [Companion] User: hello" in prompts[0]


def test_the_brief_has_the_reminders_of_today(now: datetime, tmp_path: Path) -> None:
    """At 1:00 before the change in spring: one is at 10:00, and one at 0:30 of the next day."""
    context = FeatureContext(
        AppConfig(brief=BriefSection(enabled=True), discord=DiscordSection(owner_user_id=7)), None, None,
        memory_dir=tmp_path, logs_dir=tmp_path / "logs")
    for text, due in (("today", datetime(2026, 3, 29, 10, 0)), ("tomorrow", datetime(2026, 3, 30, 0, 30))):
        store = ReminderStore(tmp_path / "reminders.json", 50, clock=lambda: due.astimezone(timezone.utc) - HOUR)
        store.add(7, 1, HOUR, text)
    early = datetime(2026, 3, 29, 0, 0, tzinfo=timezone.utc).astimezone()
    shown = daily_brief.DailyBrief(context)._reminders(early)  # noqa: SLF001
    assert "10:00 today" in shown and "tomorrow" not in shown


def test_the_page_counts_a_message_for_the_day_it_was_written(now: datetime, tmp_path: Path) -> None:
    ui = BrainUI(FeatureContext(AppConfig(), None, said(tmp_path, BEFORE), memory_dir=tmp_path / "memory", logs_dir=tmp_path / "logs"))
    ui._read_changed_chats(now)  # noqa: SLF001
    (_stamp, days, _replies), = ui._chats.values()  # noqa: SLF001
    assert dict(days) == {date(2026, 10, 24): 1}


def test_a_nightly_job_knows_when_last_night_was(now: datetime) -> None:
    """At 1:00 after the change, 3 o'clock was in the summer time of the day before."""
    early = datetime(2026, 10, 25, 1, 30, tzinfo=timezone.utc).astimezone()  # 2:30, the second one
    assert latest_night(early, 3) == datetime(2026, 10, 24, 1, 0, tzinfo=timezone.utc)
    assert latest_night(now, 3) == datetime(2026, 10, 25, 2, 0, tzinfo=timezone.utc)


def test_the_chat_list_of_the_terminal_shows_the_time_it_was(now: datetime) -> None:
    assert human_time(BEFORE, now) == "Yesterday 00:30"


def test_which_zone_a_clock_has(now: datetime) -> None:
    own, named = timezone(5 * HOUR), ZoneInfo("Europe/Berlin")  # the first as in the other tests
    assert zone_of(now) is None and zone_of(now.astimezone(own)) is own and zone_of(now.astimezone(named)) is named
