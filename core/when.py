"""Times as people and the model write them. ``parse_due``: when a reminder comes. ``parse_period``: when something was said.

Both take an aware ``now`` and return times in UTC. A clock time, a day and a week go by the clock on the wall, so "tomorrow 10:00"
and "1d" stay right when the clocks change; hours and minutes are counted. ``tz`` is for tests: None is the zone of this PC.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone, tzinfo
import re

NIGHT_ENDS = timedelta(hours=5)  # what is said at 2:00 still belongs to the day before
DEFAULT_TIME = time(9)  # of a day without a time

_UNITS = {
    **dict.fromkeys(("s", "sec", "secs", "second", "seconds"), "seconds"), **dict.fromkeys(("m", "min", "mins", "minute", "minutes"), "minutes"),
    **dict.fromkeys(("h", "hr", "hrs", "hour", "hours"), "hours"), **dict.fromkeys(("d", "day", "days"), "days"),
    **dict.fromkeys(("w", "wk", "week", "weeks"), "weeks"),
}
_MONTH = {"month": 30, "months": 30, "year": 365, "years": 365}
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
_PARTS = {"morning": time(9), "noon": time(12), "afternoon": time(15), "evening": time(19), "night": time(21)}

_AMOUNT = re.compile(r"(\d{1,6}(?:\.\d{1,3})?)\s*([a-z]+)(?:\s*,?\s*(?:and\s+)?|$)")
_CLOCK = re.compile(r"(?:\bat\s+)?\b(\d{1,2})(?:[:.](\d\d)(?::\d\d)?)?\s*(am|pm|o'clock)?(?![\w:.-])")
_ISO = re.compile(r"\b(\d{4})-(\d\d)-(\d\d)\b")


def _name(word: str, names: tuple[str, ...]) -> int | None:
    """Which of ``names`` it is: the whole word, or its first letters, from three on."""
    found = [i for i, name in enumerate(names) if len(word) >= 3 and name.startswith(word)]
    return found[0] if found else None


def _clean(text: str) -> str:
    text = " ".join(text.lower().replace("a.m.", "am").replace("p.m.", "pm").split()).strip(" .!?")
    text = re.sub(r"\bhalf an hour\b", "30 minutes", text.removesuffix(" from now"))
    return re.sub(r"\ban? (?=(?:second|minute|hour|day|week|month|year)\b)", "1 ", text)


def _day(text: str, today: date, *, ahead: bool) -> tuple[date, str] | None:
    """The day that is named in ``text``, and the rest of it. A weekday or a day of a month is the next one, or else the last one."""
    if match := _ISO.search(text):
        return date(*map(int, match.groups())), (text[: match.start()] + " " + text[match.end():]).strip(" t,")
    around = {"today": 0, "tonight": 0, "yesterday": -1, "tomorrow": 1, "tmrw": 1, "tmr": 1}
    for match in re.finditer(r"[a-z]+", text):
        word = match[0]
        rest = text[: match.start()] + " " + text[match.end():]
        if word in around:
            return today + timedelta(days=around[word]), rest + (" night" if word == "tonight" else "")
        weekday = _name(word, _WEEKDAYS)
        if weekday is not None:
            away = (weekday - today.weekday()) % 7
            rest = re.sub(r"\b(on|this|next|last|coming)\b", " ", rest)
            if ahead:
                return today + timedelta(days=away or (7 if re.search(r"\bnext\b", text) else 0)), rest
            return today - timedelta(days=(7 - away) % 7 or 7), rest
        month = _name(word, _MONTHS)
        near = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\b(?![:.]\d)(?:\s+of)?\s*$", text[: match.start()]) or re.match(
            r"\s*(\d{1,2})(?:st|nd|rd|th)?\b(?![:.]\d|\s*[ap]m)", text[match.end():])
        if month is not None and near:
            rest = text[: match.start()].removesuffix(near[0]) + " " + text[match.end():].removeprefix(near[0])
            found = date(today.year, month + 1, int(near[1]))
            if ahead and found < today:
                found = date(today.year + 1, month + 1, int(near[1]))
            elif not ahead and found > today:
                found = date(today.year - 1, month + 1, int(near[1]))
            return found, rest
    return None


def _utc(local: datetime, tz: tzinfo | None) -> datetime:
    """``local`` is what the clock on the wall shows."""
    return (local.replace(tzinfo=tz) if tz else local).astimezone(timezone.utc)


def _amounts(text: str) -> dict[str, float] | None:
    """"1h 30m" -> {"hours": 1, "minutes": 30}. None if there is anything else in it."""
    found: dict[str, float] = {}
    at = 0
    while at < len(text):
        match = _AMOUNT.match(text, at)
        unit = _UNITS.get(match[2]) if match else None
        if match is None or unit is None or unit in found:
            return None
        found[unit], at = float(match[1]), match.end()
    return found or None


def parse_due(text: str, now: datetime, *, tz: tzinfo | None = None) -> datetime | None:
    """``10m``, ``1h 30m``, ``18:30``, ``tomorrow 9am``, ``friday``, ``2026-12-28 09:00``. None if it is not a time.

    It may be in the past, if it names its day. A time without a day is the next one, a day without a time is at nine.
    """
    try:
        return _due(re.sub(r"^(in|on|for) ", "", _clean(text)), now, tz)
    except (ValueError, OverflowError, OSError):  # there is no such day or hour, or it is too far away
        return None


def _due(text: str, now: datetime, tz: tzinfo | None) -> datetime | None:
    local = now.astimezone(tz).replace(tzinfo=None)
    if amounts := _amounts(text):
        days = timedelta(days=amounts.pop("days", 0), weeks=amounts.pop("weeks", 0))
        start = _utc(local + days, tz) if days else now.astimezone(timezone.utc)
        return start + timedelta(**amounts)
    if re.fullmatch(r"\d{4}-\d\d-\d\d[t ]\d\d:\d\d(:\d\d(\.\d+)?)?(z|[+-]\d\d:?\d\d)?", text):
        exact = datetime.fromisoformat(text.upper())
        return exact.astimezone(timezone.utc) if exact.tzinfo else _utc(exact, tz)
    day, rest = _day(text, local.date(), ahead=True) or (None, text)
    rest = re.sub(r"\bmidnight\b", "24:00", rest)
    part = next((name for name in _PARTS if re.search(rf"\b{name}\b", rest)), None)
    if part:
        rest = re.sub(rf"\b(in the |this |at )?{part}\b", " ", rest)
    clock = _CLOCK.search(rest)
    if clock:
        rest = rest[: clock.start()] + rest[clock.end():]
        if not (clock[2] or clock[3] or day or part or "at" in clock[0]):
            return None  # "10" may be minutes
    if rest.replace(",", " ").strip() not in ("", "at", "on", "the") or not (clock or day or part):
        return None  # something else is in it: better ask than guess
    hour, minute = (int(clock[1]), int(clock[2] or 0)) if clock else ((_PARTS[part] if part else DEFAULT_TIME).hour, 0)
    if clock and clock[3] in ("am", "pm"):
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if clock[3] == "pm" else 0)
    elif clock and part in ("afternoon", "evening", "night") and 5 <= hour < 12:
        hour += 12
    elif clock and part == "night" and hour == 12:
        hour = 24
    if part == "night" and hour < 5:  # tonight at 1
        hour += 24
    due = datetime.combine(day or local.date(), time(0)) + timedelta(hours=hour, minutes=minute)
    if hour > 28 or (hour > 24 and part != "night") or minute > 59:
        return None
    if due <= local and day is None:
        due += timedelta(days=1)
    elif due <= local and any(_name(word, _WEEKDAYS) is not None for word in re.findall("[a-z]+", text)):
        due += timedelta(days=7)
    return _utc(due, tz)


def parse_period(text: str, now: datetime, *, tz: tzinfo | None = None) -> tuple[datetime, datetime] | None:
    """``yesterday``, ``last week``, ``3 days ago``, ``monday``, ``december``, ``2026-12-14 to 2026-12-20``: from when to when.

    On the wide side, because people are not exact. None if it is not a time.
    """
    try:
        period = _period(re.sub(r"^(in|on|from|since|during|the) ", "", _clean(text)), now.astimezone(tz).replace(tzinfo=None))
        return (_utc(period[0], tz), _utc(period[1], tz)) if period else None
    except (ValueError, OverflowError, OSError):
        return None


def _period(text: str, now: datetime) -> tuple[datetime, datetime] | None:
    today = datetime.combine(now.date(), time(0))
    ends = re.split(r"\s+(?:to|until|till|and|-|–)\s+|\.\.|/", text.removeprefix("between "))
    if len(ends) == 2:
        first, last = _period(ends[0], now), _period(ends[1], now)
        return (min(first[0], last[0]), max(first[1], last[1])) if first and last else None
    if match := re.fullmatch(r"(?:last|past|the last|the past) (\d{1,4}) ([a-z]+)", text):
        return (now - span, now) if (span := _span(match[1], match[2])) else None
    if match := re.fullmatch(r"(?:about |around )?(\d{1,4}) ([a-z]+) (?:ago|before|earlier)", text):
        if not (span := _span(match[1], match[2])):
            return None
        if span < timedelta(days=1):
            return now - 2 * span, now
        slack = max(span / 4, timedelta(days=1))
        day = datetime.combine((now - span).date(), time(0))
        return day - slack, min(day + slack + timedelta(days=1) + NIGHT_ENDS, now)
    if text == "last night":
        return today - timedelta(hours=6), today + timedelta(hours=6)
    if match := re.fullmatch(r"(this|last|previous) (week|month|year)", text):
        this = {"week": today - timedelta(days=today.weekday()), "month": today.replace(day=1),
                "year": today.replace(month=1, day=1)}[match[2]]
        if match[1] == "this":
            return this, now
        before = this - timedelta(days=1)
        start = {"week": this - timedelta(days=7), "month": before.replace(day=1), "year": before.replace(month=1, day=1)}[match[2]]
        return start, this + NIGHT_ENDS
    month = _name(text.removeprefix("last "), _MONTHS)
    if month is not None or re.fullmatch(r"\d{4}-\d\d", text):
        year, number = map(int, text.split("-")) if month is None else (today.year - (month + 1 > today.month), month + 1)
        first = datetime(year, number, 1)
        return first, (first + timedelta(days=32)).replace(day=1) + NIGHT_ENDS
    if text in ("this morning", "this afternoon", "this evening"):
        text = "today"
    if (day := _day(text, today.date(), ahead=False)) is None:
        return None
    start = datetime.combine(day[0], time(0))
    return start, start + timedelta(days=1) + NIGHT_ENDS


def _span(number: str, unit: str) -> timedelta | None:
    if unit in _MONTH:
        return timedelta(days=int(number) * _MONTH[unit])
    return timedelta(**{_UNITS[unit]: int(number)}) if unit in _UNITS and int(number) else None
