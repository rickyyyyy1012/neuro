"""``core.when``: everyday ways to say a time, and times that must not be guessed. The time zone is UTC."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from core.when import parse_due, parse_period, parse_repeat, parse_span

NOW = datetime(2026, 12, 25, 14, 30, tzinfo=timezone.utc)  # a Friday
NIGHT = datetime(2026, 12, 26, 0, 30, tzinfo=timezone.utc)  # the night after it


def _due(text: str, now: datetime = NOW) -> str | None:
    due = parse_due(text, now, tz=timezone.utc)
    return due and f"{due:%Y-%m-%d %H:%M}"


@pytest.mark.parametrize(("text", "due"), [
    ("tonight at 1", "26 01:00"), ("tonight 3am", "26 03:00"), ("2 in the night", "26 02:00"),
    ("1am", "26 01:00"), ("tonight at 8", "26 20:00"), ("tonight at 12", "27 00:00"), ("tonight at 12:15", "27 00:15"),
    ("tonight at 12:45", "26 00:45"), ("tomorrow night at 1", "28 01:00"), ("saturday night at 1", "27 01:00"),
])
def test_tonight_after_midnight_is_the_night_that_is_going_on(text: str, due: str) -> None:
    assert _due(text, NIGHT) == f"2026-12-{due}"


def test_tonight_at_a_time_that_has_passed_is_the_next_night() -> None:
    assert _due("tonight at 1", NIGHT.replace(hour=2)) == "2026-12-27 01:00"


@pytest.mark.parametrize(("text", "due"), [
    ("at 9 jan 5", "2027-01-05 09:00"), ("9 jan 5th", "2027-01-05 09:00"), ("5th jan 10", "2027-01-05 10:00"), ("9:30 jan 5", "2027-01-05 09:30"),
    ("9 jan 5pm", "2027-01-09 17:00"), ("jan 5 at 9", "2027-01-05 09:00"), ("9 jan 5", None), ("9 jan 5 o'clock", "2027-01-09 17:00"),
    ("tomorrow at 5", "2026-12-26 17:00"), ("tomorrow at 7", "2026-12-26 07:00"), ("saturday at 3", "2026-12-26 15:00"),
    ("tomorrow at 5am", "2026-12-26 05:00"), ("tomorrow 5:00", "2026-12-26 05:00"), ("tomorrow morning at 5", "2026-12-26 05:00"),
    ("friday at 3", "2026-12-25 15:00"), ("friday at 2", "2027-01-01 14:00"), ("2026-12-28 at 5", "2026-12-28 17:00"),
])
def test_a_time_that_was_read_wrongly(text: str, due: str | None) -> None:
    assert _due(text) == due


@pytest.mark.parametrize(("text", "due"), [
    ("in two hours", "2026-12-25 16:30"), ("one hour", "2026-12-25 15:30"), ("twenty-five minutes", "2026-12-25 14:55"),
    ("forty five minutes", "2026-12-25 15:15"), ("in an hour and a half", "2026-12-25 16:00"), ("two and a half hours", "2026-12-25 17:00"),
    ("2 hours and a half", "2026-12-25 17:00"), ("in a quarter of an hour", "2026-12-25 14:45"), ("in a couple of hours", "2026-12-25 16:30"),
    ("half past 5", "2026-12-25 17:30"), ("at half past five", "2026-12-25 17:30"), ("half past 5 am", "2026-12-26 05:30"),
    ("quarter to 5", "2026-12-25 16:45"), ("a quarter past 9 tomorrow", "2026-12-26 09:15"), ("ten past 6", "2026-12-25 18:10"),
    ("20 minutes to 6", "2026-12-25 17:40"), ("quarter to 1 pm", "2026-12-26 12:45"), ("quarter to 12 pm", None), ("tomorrow at nine", "2026-12-26 09:00"),
    ("day after tomorrow", "2026-12-27 09:00"), ("the day after tomorrow at 10", "2026-12-27 10:00"),
    ("in a month", "2027-01-25 14:30"), ("in two months", "2027-02-25 14:30"), ("in a year", "2027-12-25 14:30"),
    ("on the 31st", "2026-12-31 09:00"), ("the 5th at 18:00", "2027-01-05 18:00"), ("on the 25th", "2027-01-25 09:00"), ("the 25th at 18:00", "2026-12-25 18:00"),
    ("jan 5 2027", "2027-01-05 09:00"), ("5 january 2027 at 10", "2027-01-05 10:00"), ("january 5th, 2027 18:30", "2027-01-05 18:30"),
    ("jan 5 2020", "2020-01-05 09:00"),  # passed: the caller says so
    ("friday january 1", "2027-01-01 09:00"), ("friday, 1 january at 10", "2027-01-01 10:00"), ("Monday 2026-12-28 09:00", "2026-12-28 09:00"),
])
def test_everyday_words(text: str, due: str | None) -> None:
    assert _due(text) == due


@pytest.mark.parametrize("text", [
    "ten", "saturday january 1", "tuesday 2026-12-28 09:00", "on the 32nd", "the 0th", "10 to 5", "a few minutes", "half to 5", "feb 30 2027",
    "friday the 13th", "one two hours", "2nd monday",
])
def test_what_is_still_not_clear(text: str) -> None:
    assert _due(text) is None


def test_a_month_later_is_never_past_its_end() -> None:
    assert _due("in a month", datetime(2027, 1, 31, 10, 0, tzinfo=timezone.utc)) == "2027-02-28 10:00"


@pytest.mark.parametrize(("text", "rhythm", "first"), [
    ("everyday at 9", "every day at 09:00", "12-26 09:00"), ("every two weeks", "every 2 weeks at 09:00", "01-08 09:00"),
    ("every two hours", "every 2 hours", "12-25 16:30"), ("every other friday at 18:00", "every 2 weeks at 18:00", "12-25 18:00"),
    ("every other monday", "every 2 weeks at 09:00", "12-28 09:00"), ("every day at half past 8", "every day at 08:30", "12-26 08:30"),
    ("every evening at half past eight", "every day at 20:30", "12-25 20:30"),
])
def test_everyday_words_for_a_rhythm(text: str, rhythm: str, first: str) -> None:
    found = parse_repeat(text, NOW, tz=timezone.utc)
    assert found and (str(found[0]), f"{found[1]:%m-%d %H:%M}") == (rhythm, first)
    assert parse_repeat(rhythm, NOW, tz=timezone.utc)[0] == found[0]  # it is stored in these words
    assert _due(text) is None


@pytest.mark.parametrize("text", ["every day 9 to 5", "every year", "every other month", "every 2nd friday", "every day on the 5th"])
def test_what_is_still_not_a_rhythm(text: str) -> None:
    assert parse_repeat(text, NOW, tz=timezone.utc) is None


@pytest.mark.parametrize(("text", "span"), [
    ("tomorrow", "26 00:00-27 00:00"), ("saturday evening", "26 17:00-27 00:00"), ("tonight", "25 18:00-26 05:00"),
    ("this evening", "25 17:00-26 00:00"), ("the 31st", "31 00:00-01 00:00"), ("day after tomorrow", "27 00:00-28 00:00"),
    ("tomorrow at 9", None), ("9:00", None), ("tomorrow noon", None), ("pills", None), ("tomorrow pills", None), ("", None), ("9 jan 5", None),
])
def test_a_span_is_a_day_without_a_time(text: str, span: str | None) -> None:
    found = parse_span(text, NOW, tz=timezone.utc)
    assert (found and f"{found[0]:%d %H:%M}-{found[1]:%d %H:%M}") == span


def test_when_something_was_said_two_days_ago() -> None:
    day = datetime(2026, 12, 23, tzinfo=timezone.utc)
    for text in ("the day before yesterday", "two days ago", "23 december 2026", "wednesday december 23"):
        start, end = parse_period(text, NOW, tz=timezone.utc) or (NOW, NOW)
        assert start <= day < end <= NOW
