"""``core.when``: the times that people and the model write. The clock and the time zone are made up."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from core.when import Repeat, parse_due, parse_period, parse_repeat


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
    ("18:30", "12-25 18:30"), ("10:00", "12-26 10:00"), ("at 10", "12-25 22:00"), ("6pm", "12-25 18:00"), ("6:15 p.m.", "12-25 18:15"),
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
    "", "10", "soon", "now", "m", "umpteen m", "-5m", "25:00", "10:75", "13pm", "2026-02-30", "every day at 9", "tomorrow after lunch",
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


def _repeat(text: str, start: str | None = None, now: datetime = NOW) -> tuple[str, str] | None:
    found = parse_repeat(text, now, start=start, tz=ZONE)
    return found and (str(found[0]), f"{found[1].astimezone(ZONE):%m-%d %H:%M}")


@pytest.mark.parametrize(("text", "rhythm", "first"), [
    ("every day at 9", "every day at 09:00", "12-26 09:00"), ("Daily at 6pm.", "every day at 18:00", "12-25 18:00"),
    ("at 9 every day", "every day at 09:00", "12-26 09:00"), ("every day", "every day at 09:00", "12-26 09:00"),
    ("every night at 11", "every day at 23:00", "12-25 23:00"), ("each day at midnight", "every day at 00:00", "12-26 00:00"),
    ("every weekday at 8:30", "every weekday at 08:30", "12-28 08:30"), ("weekdays at 8:30", "every weekday at 08:30", "12-28 08:30"),
    ("monday to friday at 8:30", "every weekday at 08:30", "12-28 08:30"), ("every mon-fri 8:30", "every weekday at 08:30", "12-28 08:30"),
    ("every monday and thursday 18:00", "every monday and thursday at 18:00", "12-28 18:00"),
    ("every mon, wed and fri at 3pm", "every monday, wednesday and friday at 15:00", "12-25 15:00"),
    ("every weekend at 10", "every saturday and sunday at 10:00", "12-26 10:00"), ("mondays at 9", "every monday at 09:00", "12-28 09:00"),
    ("every week on monday and thursday 9:00", "every monday and thursday at 09:00", "12-28 09:00"),
    ("every week", "every friday at 09:00", "01-01 09:00"), ("every 2 weeks on friday at 18:00", "every 2 weeks at 18:00", "12-25 18:00"),
    ("every other day at 9", "every 2 days at 09:00", "12-27 09:00"), ("every day at 9 starting monday", "every day at 09:00", "12-28 09:00"),
    ("every 2 hours", "every 2 hours", "12-25 16:30"), ("hourly", "every hour", "12-25 15:30"), ("every 1h 30m", "every 90 minutes", "12-25 16:00"),
    ("every half hour", "every 30 minutes", "12-25 15:00"), ("every 2 hours from 9:00", "every 2 hours", "12-25 15:00"),
    ("every 5 minutes", "every 5 minutes", "12-25 14:35"),  # the caller says that it is too often
    ("every month on the 1st at 10", "every month on the 1st at 10:00", "01-01 10:00"),
    ("on the 1st of every month at 10", "every month on the 1st at 10:00", "01-01 10:00"),
    ("every last day of the month at 18:00", "every month on the last day at 18:00", "12-31 18:00"),
    ("monthly on the 30th", "every month on the 30th or last day at 09:00", "12-30 09:00"),
    ("every month", "every month on the 25th at 09:00", "01-25 09:00"),
])
def test_what_comes_again(text: str, rhythm: str, first: str) -> None:
    assert _repeat(text) == (rhythm, first)
    assert parse_due(text, NOW, tz=ZONE) is None  # never taken for a single time


@pytest.mark.parametrize(("text", "start", "rhythm", "first"), [  # as the model fills in its two arguments
    ("every weekday", "8:00", "every weekday at 08:00", "12-28 08:00"), ("every weekday at 8:00", "8:00", "every weekday at 08:00", "12-28 08:00"),
    ("monday and thursday", "18:00", "every monday and thursday at 18:00", "12-28 18:00"), ("daily", "2026-12-25 08:00", "every day at 08:00", "12-26 08:00"),
    ("every day", "2026-12-28T09:00:00+01:00", "every day at 09:00", "12-28 09:00"), ("every day at 18:00", "monday", "every day at 18:00", "12-28 18:00"),
    ("every week", "monday 9:00", "every monday at 09:00", "12-28 09:00"), ("every 2 hours", "in 2h", "every 2 hours", "12-25 16:30"),
    ("every 2 hours", "now", "every 2 hours", "12-25 16:30"), ("every 2 hours", "tomorrow 9:00", "every 2 hours", "12-26 09:00"),
    ("every month", "2027-01-31 10:00", "every month on the last day at 10:00", "01-31 10:00"),
    ("every month on the 1st", "10:00", "every month on the 1st at 10:00", "01-01 10:00"),
])
def test_what_comes_again_with_its_first_time_apart(text: str, start: str, rhythm: str, first: str) -> None:
    assert _repeat(text, start) == (rhythm, first)


@pytest.mark.parametrize("text", [
    "", "every", "every 30 seconds", "every year", "every blue moon", "every day except sunday", "every day for 2 weeks",
    "every day until friday at 9", "every monday to thursday at 8", "every 2 hours today", "every 2 hours until 18:00", "every first monday of the month",
    "every 2nd monday", "every month on the 45th", "every monday at midnight", "every day at 9 and 21", "every day at 25:00",
    "every day at 9 to take pills", "every 999 days", "every " + "9" * 400 + " days",
])
def test_what_is_not_a_rhythm(text: str) -> None:
    assert _repeat(text) is None and _repeat(text, "9:00") is None


def _series(rhythm: str, first: str, count: int) -> list[str]:
    """What comes after ``first``, each computed from the one before."""
    repeat, due = parse_repeat(rhythm, NOW, tz=ZONE)[0], parse_due(first, NOW - timedelta(days=400), tz=ZONE)
    found = []
    for _ in range(count):
        last, due = repeat.last_and_next(due, due, tz=ZONE)
        assert last < due
        found.append(f"{due.astimezone(ZONE):%m-%d %H:%M}")
    return found


def test_a_rhythm_goes_by_the_clock_on_the_wall() -> None:
    assert _series("every day at 9", "2026-03-27 09:00", 3) == ["03-28 09:00", "03-29 09:00", "03-30 09:00"]
    assert _series("every day at 9", "2026-10-24 09:00", 2) == ["10-25 09:00", "10-26 09:00"]
    # 2:30 is there twice on the 25th of october, and not at all on the 29th of march: 1:30 in UTC is 3:30 then
    repeat, _ = parse_repeat("every day at 2:30", NOW, tz=ZONE)
    skipped = repeat.on_or_after(datetime(2026, 3, 29).date(), ZONE)
    assert skipped == datetime(2026, 3, 29, 1, 30, tzinfo=timezone.utc)
    assert repeat.last_and_next(skipped, skipped, tz=ZONE)[1] == datetime(2026, 3, 30, 0, 30, tzinfo=timezone.utc)
    assert _series("every day at 2:30", "2026-10-24 02:30", 2) == ["10-25 02:30", "10-26 02:30"]
    assert _series("every 2 hours", "2026-03-28 23:00", 2) == ["03-29 01:00", "03-29 04:00"]  # hours are counted


def test_a_short_month_does_not_move_the_next_one() -> None:
    assert _series("every month on the 31st at 10", "2026-01-31 10:00", 4) == ["02-28 10:00", "03-31 10:00", "04-30 10:00", "05-31 10:00"]
    assert _series("every month on the 30th at 10", "2026-01-30 10:00", 2) == ["02-28 10:00", "03-30 10:00"]


def test_the_last_one_that_was_missed_and_the_next() -> None:
    for rhythm, first, last, following in (
        ("every weekday at 8", "2026-12-15 08:00", "12-25 08:00", "12-28 08:00"), ("every 2 hours", "2026-12-20 09:00", "12-25 13:00", "12-25 15:00"),
        ("every 3 days at 9", "2026-12-17 09:00", "12-23 09:00", "12-26 09:00"), ("every day at 9", "2026-12-25 09:00", "12-25 09:00", "12-26 09:00"),
    ):
        repeat = parse_repeat(rhythm, NOW, tz=ZONE)[0]
        found = repeat.last_and_next(parse_due(first, NOW, tz=ZONE), NOW, tz=ZONE)
        assert [f"{due.astimezone(ZONE):%m-%d %H:%M}" for due in found] == [last, following]


def test_the_words_of_a_rhythm_are_read_back() -> None:
    at = Repeat().at.replace(hour=23, minute=5)
    rhythms = [
        *(Repeat(minutes=n) for n in (15, 60, 90, 120, 1440)), *(Repeat(days=n, at=at) for n in (1, 2, 14, 30)),
        *(Repeat(month_day=n, at=at) for n in range(1, 32)),
        *(Repeat(weekdays=frozenset(i for i in range(7) if bits >> i & 1), at=at) for bits in range(1, 127)),
    ]
    for now in (NOW, datetime(2026, 3, 29, 1, 59, tzinfo=ZONE), datetime(2028, 2, 29, 23, 59, tzinfo=ZONE)):
        assert [parse_repeat(str(rhythm), now, tz=ZONE)[0] for rhythm in rhythms] == rhythms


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
