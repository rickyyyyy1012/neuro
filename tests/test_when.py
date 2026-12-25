"""``core.when``: the times that people and the model write. The clock and the time zone are made up."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from core.when import parse_due, parse_period


class Zone(tzinfo):
    """One hour ahead of UTC, two from 2026-03-29 1:00 UTC to 2026-10-25 1:00 UTC."""

    def utcoffset(self, moment: datetime | None) -> timedelta:
        assert moment is not None
        wall = moment.replace(tzinfo=None)
        summer = datetime(2026, 3, 29, 3) <= wall < datetime(2026, 10, 25, 3 - moment.fold)
        return timedelta(hours=2 if summer else 1)

    def dst(self, moment: datetime | None) -> timedelta:
        return self.utcoffset(moment) - timedelta(hours=1)

    def tzname(self, moment: datetime | None) -> str:
        return "made up"


ZONE = Zone()
NOW = datetime(2026, 12, 25, 14, 30, tzinfo=ZONE)  # a Friday


def _due(text: str, now: datetime = NOW) -> str | None:
    due = parse_due(text, now, tz=ZONE)
    assert due is None or due.tzinfo is timezone.utc
    return due and f"{due.astimezone(ZONE):%m-%d %H:%M}"


@pytest.mark.parametrize(("text", "due"), [
    ("10m", "12-25 14:40"), ("in 2 hours", "12-25 16:30"), ("1h30m", "12-25 16:00"), ("1.5h", "12-25 16:00"),
    ("an hour and 20 minutes", "12-25 15:50"), ("half an hour", "12-25 15:00"), ("10 minutes from now", "12-25 14:40"),
    ("1d", "12-26 14:30"), ("a week", "01-01 14:30"),
    ("18:30", "12-25 18:30"), ("10:00", "12-26 10:00"), ("at 10", "12-26 10:00"), ("6pm", "12-25 18:00"), ("6:15 p.m.", "12-25 18:15"),
    ("12am", "12-26 00:00"), ("noon", "12-26 12:00"), ("midnight", "12-26 00:00"),
    ("tomorrow at 10", "12-26 10:00"), ("9am tomorrow", "12-26 09:00"), ("tomorrow", "12-26 09:00"),
    ("tomorrow evening at 8", "12-26 20:00"), ("tonight", "12-25 21:00"), ("tonight at 8", "12-25 20:00"), ("tonight at 1", "12-26 01:00"),
    ("today 10:00", "12-25 10:00"),  # passed: the caller says so
    ("friday 18:00", "12-25 18:00"), ("friday 9:00", "01-01 09:00"), ("next friday", "01-01 09:00"), ("on monday at 7:30", "12-28 07:30"),
    ("2026-12-28 09:00", "12-28 09:00"), ("2026-12-28T09:00:00+01:00", "12-28 09:00"), ("2026-12-28T09:00:00Z", "12-28 10:00"),
    ("2026-12-28", "12-28 09:00"), ("dec 31 23:59", "12-31 23:59"), ("5th of january at 18:00", "01-05 18:00"),
])
def test_when_a_reminder_comes(text: str, due: str) -> None:
    assert _due(text) == due


@pytest.mark.parametrize("text", [
    "", "10", "soon", "now", "m", "ten m", "-5m", "25:00", "10:75", "13pm", "2026-02-30", "every day at 9", "tomorrow after lunch",
    "2h to call mom", "friday the 13th", "5m 5m", "9" * 400 + "s",
])
def test_what_is_not_a_time(text: str) -> None:
    assert _due(text) is None


def test_the_clock_on_the_wall_counts_when_the_clocks_change() -> None:
    evening = datetime(2026, 3, 28, 20, 0, tzinfo=ZONE)  # the night is an hour shorter
    assert _due("tomorrow 10:00", evening) == "03-29 10:00" and _due("1d", evening) == "03-29 20:00"
    assert parse_due("1d", evening, tz=ZONE) - evening == timedelta(hours=23)
    assert parse_due("24h", evening, tz=ZONE) - evening == timedelta(hours=24)
    longer = datetime(2026, 10, 24, 20, 0, tzinfo=ZONE)
    assert parse_due("tomorrow 20:00", longer, tz=ZONE) - longer == timedelta(hours=25)


@pytest.mark.parametrize(("text", "start", "end"), [
    ("today", "12-25 00:00", "12-26 05:00"), ("yesterday", "12-24 00:00", "12-25 05:00"), ("yesterday evening", "12-24 00:00", "12-25 05:00"),
    ("last night", "12-24 18:00", "12-25 06:00"), ("last week", "12-14 00:00", "12-21 05:00"), ("this week", "12-21 00:00", "12-25 14:30"),
    ("last month", "11-01 00:00", "12-01 05:00"), ("november", "11-01 00:00", "12-01 05:00"), ("2026-11", "11-01 00:00", "12-01 05:00"),
    ("3 days ago", "12-21 00:00", "12-24 05:00"), ("2 hours ago", "12-25 10:30", "12-25 14:30"), ("the past 3 days", "12-22 14:30", "12-25 14:30"),
    ("monday", "12-21 00:00", "12-22 05:00"), ("last friday", "12-18 00:00", "12-19 05:00"), ("5 december", "12-05 00:00", "12-06 05:00"),
    ("2026-12-14 to 2026-12-20", "12-14 00:00", "12-21 05:00"), ("between monday and wednesday", "12-21 00:00", "12-24 05:00"),
])
def test_when_something_was_said(text: str, start: str, end: str) -> None:
    period = parse_period(text, NOW, tz=ZONE)
    assert period is not None and [f"{t.astimezone(ZONE):%m-%d %H:%M}" for t in period] == [start, end]


@pytest.mark.parametrize("text", ["", "recently", "the other day", "2026-13-01", "0 days ago", "before that"])
def test_what_is_not_a_period(text: str) -> None:
    assert parse_period(text, NOW, tz=ZONE) is None
