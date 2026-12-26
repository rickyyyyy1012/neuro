"""Times as people and the model write them. ``parse_due``: when a reminder comes. ``parse_repeat``: when one comes again and again.
``parse_span``: a whole day or evening, to find what is in it. ``parse_period``: when something was said.

All take an aware ``now`` and return times in UTC. A clock time, a day and a week go by the clock on the wall, so "tomorrow 10:00"
and "1d" stay right when the clocks change; hours and minutes are counted. ``tz`` is for tests: None is the zone of this PC.
"""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo
import re
from typing import NamedTuple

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
_PART_HOURS = {"morning": (5, 12), "afternoon": (12, 18), "evening": (17, 24), "night": (18, 29)}  # noon is a time, not a while
_SMALL_HOURS = 6  # "tomorrow at 5" is in the afternoon. Who means the morning says so, or writes 5:00

_TO_NINETEEN = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen",
                "fifteen", "sixteen", "seventeen", "eighteen", "nineteen")
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50}
_NUMBERS = {word: number for number, word in enumerate(_TO_NINETEEN, 1)}
_NUMBER_WORDS = re.compile(rf"\b(?:({'|'.join(_TENS)})(?:[- ]({'|'.join(_TO_NINETEEN[:9])}))?|({'|'.join(_TO_NINETEEN)}))\b")
_UNIT_WORD = r"(?:second|minute|hour|day|week|month|year)s?\b"
_OPEN = "o'clock"
# Not "10 to 5", which may be from ten to five.
_PAST = re.compile(r"\b(half(?= past)|(?:a )?quarter|\d{1,2} minutes?|\d{1,2}(?= past)) (past|to) (\d{1,2})\b(?![:.]\d)(?: ?(am|pm|o'clock)\b)?")

_AMOUNT = re.compile(r"(\d{1,6}(?:\.\d{1,3})?)\s*([a-z]+)(?:\s*,?\s*(?:and\s+)?|$)")
_CLOCK = re.compile(r"(?:\bat\s+)?\b(\d{1,2})(?:[:.](\d\d)(?::\d\d)?)?\s*(am|pm|o'clock)?(?![\w:.-])")
_ISO = re.compile(r"\b(\d{4})-(\d\d)-(\d\d)\b")


def _name(word: str, names: tuple[str, ...]) -> int | None:
    """Which of ``names`` it is: the whole word, or its first letters, from three on."""
    found = [i for i, name in enumerate(names) if len(word) >= 3 and name.startswith(word)]
    return found[0] if found else None


def _number(match: re.Match[str]) -> str:
    return str(_NUMBERS[match[3]] if match[3] else _TENS[match[1]] + _NUMBERS.get(match[2], 0))


def _past(match: re.Match[str]) -> str:
    """"half past 5" -> "5:30 o'clock", which is as open as "at 5" about the half of the day."""
    amount, side, hour, half = match.groups()
    minute = 30 if amount == "half" else 15 if "quarter" in amount else int(amount.split()[0])
    hour = int(hour)
    if not 1 <= minute <= 59 or side == "to" and half in ("am", "pm") and hour == 12:
        return match[0]
    if side == "to":
        hour, minute = (hour - 1 or 12) if hour <= 12 else hour - 1, 60 - minute
    return f"{hour}:{minute:02} {half or _OPEN}"


def _clean(text: str) -> str:
    text = " ".join(text.lower().replace("a.m.", "am").replace("p.m.", "pm").replace("\u2019", "'").split()).strip(" .!?")
    text = _NUMBER_WORDS.sub(_number, text.removesuffix(" from now"))
    text = re.sub(r"\bhalf an hour\b", "30 minutes", text)
    text = re.sub(r"\b(?:a |1 )?quarter (?:of an )?hour\b", "15 minutes", text)
    text = re.sub(rf"\b(?:a )?couple(?: of)? (?={_UNIT_WORD})", "2 ", text)
    text = re.sub(r"\ban? (?=(?:second|minute|hour|day|week|month|year)\b)", "1 ", text)
    text = re.sub(rf"\b(\d+) and a half (?={_UNIT_WORD})", r"\1.5 ", text)
    text = re.sub(rf"\b(\d+) ({_UNIT_WORD}) and a half\b", r"\1.5 \2", text)
    return _PAST.sub(_past, text)


class _Day(NamedTuple):
    date: date
    rest: str  # the text without it
    kind: str  # "weekday", "ordinal" ("the 31st"), "date", or "near" (today, tomorrow)


def _dated(day: date, rest: str) -> _Day:
    """"friday january 1": the weekday has to be right, or else it is not clear which of the two is meant (ValueError)."""
    for word in re.findall(r"[a-z]+", rest):
        if (weekday := _name(word, _WEEKDAYS)) is not None:
            if weekday != day.weekday():
                raise ValueError("another weekday")
            rest = re.sub(rf"\b{word}\b", " ", rest)
    return _Day(day, rest, "date")


def _month_day(text: str, today: date, *, ahead: bool) -> _Day | None:
    """``5 january``, ``jan 5th``, ``january 5, 2027``. Raises ValueError if it could be two days."""
    for match in re.finditer(r"[a-z]+", text):
        if (month := _name(match[0], _MONTHS)) is None:
            continue
        head, tail = text[: match.start()], text[match.end():]
        before = re.search(r"(?<![\w:.])(\d{1,2})(st|nd|rd|th)?(?:\s+of)?\s*$", head)
        after = re.match(r"\s*(\d{1,2})(st|nd|rd|th)?\b(?![:.]\d|\s*(?:[ap]m|o'clock)\b)", tail)
        if before and after:  # one of them is the time
            if bool(before[2]) != bool(after[2]):
                before, after = (before, None) if before[2] else (None, after)
            elif re.search(r"\bat\s+$", head[: before.start()]):
                before = None
            else:
                raise ValueError("9 jan 5")
        near = before or after
        if near is None:
            continue
        head, tail = (head[: before.start()], tail) if before else (head, tail[near.end():])
        if year := re.match(r"\s*,?\s*(20\d\d)\b(?!:)", tail):
            return _dated(date(int(year[1]), month + 1, int(near[1])), f"{head} {tail[year.end():]}")
        found = date(today.year, month + 1, int(near[1]))
        if ahead and found < today:
            found = date(today.year + 1, month + 1, int(near[1]))
        elif not ahead and found > today:
            found = date(today.year - 1, month + 1, int(near[1]))
        return _dated(found, f"{head} {tail}")
    return None


def _next_with(number: int, first: date) -> date:
    """The first day from ``first`` on that has this number in its month. ValueError if there is none."""
    for days in range(62):
        if (day := first + timedelta(days=days)).day == number:
            return day
    raise ValueError("no month has that day")


def _day(text: str, today: date, *, ahead: bool, ordinals: bool = False) -> _Day | None:
    """The day that is named in ``text``. A weekday or a day of a month is the next one, or else the last one.

    ``ordinals``: "the 31st" is a day too, the next one.
    """
    if match := _ISO.search(text):
        return _dated(date(*map(int, match.groups())), (text[: match.start()] + " " + text[match.end():]).strip(" t,"))
    if match := re.search(r"\b(?:the )?day (?:after (?=tomorrow\b)|before (?=yesterday\b))(tomorrow|yesterday)\b", text):
        return _Day(today + timedelta(days=2 if match[1] == "tomorrow" else -2), text[: match.start()] + " " + text[match.end():], "near")
    if found := _month_day(text, today, ahead=ahead):
        return found
    around = {"today": 0, "tonight": 0, "yesterday": -1, "tomorrow": 1, "tmrw": 1, "tmr": 1}
    for match in re.finditer(r"[a-z]+", text):
        word = match[0]
        rest = text[: match.start()] + " " + text[match.end():]
        if word in around:
            return _Day(today + timedelta(days=around[word]), rest + (" night" if word == "tonight" else ""), "near")
        weekday = _name(word, _WEEKDAYS)
        if weekday is not None:
            away = (weekday - today.weekday()) % 7
            rest = re.sub(r"\b(on|this|next|last|coming)\b", " ", rest)
            if ahead:
                return _Day(today + timedelta(days=away or (7 if re.search(r"\bnext\b", text) else 0)), rest, "weekday")
            return _Day(today - timedelta(days=(7 - away) % 7 or 7), rest, "weekday")
    if ordinals and (match := re.search(r"\b(?:on )?(?:the )?(\d{1,2})(?:st|nd|rd|th)\b", text)):
        return _Day(_next_with(int(match[1]), today), text[: match.start()] + " " + text[match.end():], "ordinal")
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
    if match := re.fullmatch(r"(\d{1,2}) (month|year)s?", text):  # a month without that day has it on its last one
        year, month = divmod(local.year * 12 + local.month - 1 + int(match[1]) * (12 if match[2] == "year" else 1), 12)
        return _utc(local.replace(year=year, month=month + 1, day=min(local.day, monthrange(year, month + 1)[1])), tz)
    wall = _wall(text, local, soon=True)
    return _utc(wall, tz) if wall else None


def _part_of_day(text: str) -> tuple[str | None, str]:
    """Which one is named in ``text``, and the rest of it."""
    part = next((name for name in _PARTS if re.search(rf"\b{name}\b", text)), None)
    return part, re.sub(rf"\b(in the |this |at )?{part}\b", " ", text) if part else text


def _wall(text: str, local: datetime, *, soon: bool = False) -> datetime | None:
    """What the clock on the wall shows at a day, a time or both. ``soon``: "at 5", said at 10:00, is this afternoon."""
    today = local.date()
    day, rest, kind = _day(text, today, ahead=True, ordinals=soon) or (None, text, "")
    part, rest = _part_of_day(re.sub(r"\bmidnight\b", "24:00", rest))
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
    elif clock and part and part != "morning" and (1 if part == "afternoon" else 5) <= hour < 12:
        hour += 12
    elif clock and part == "night" and hour == 12:
        hour = 24
    if part == "night" and hour < 5:  # tonight at 1
        hour += 24
    if soon and hour >= 24 and part and local.hour < 5 and kind in ("", "near") and day in (None, today) and (
            hour - 24, minute) > (local.hour, local.minute):
        hour -= 24  # said after midnight, tonight is the night that is going on
    due = datetime.combine(day or today, time(0)) + timedelta(hours=hour, minutes=minute)
    if hour > 28 or (hour > 24 and part != "night") or minute > 59:
        return None
    bare = soon and clock and not part and clock[3] not in ("am", "pm") and (not clock[2] or clock[3]) and 1 <= hour < 12
    if bare and day in (None, today) and due <= local < due + timedelta(hours=12):
        return due + timedelta(hours=12)
    if due <= local:
        if day is None:
            due += timedelta(days=1)
        elif kind == "weekday":
            due += timedelta(days=7)
        elif kind == "ordinal":
            due = datetime.combine(_next_with(day.day, today + timedelta(days=1)), due.time())
    if bare and day and hour <= _SMALL_HOURS and due.date() != today:
        due += timedelta(hours=12)
    return due


def parse_span(text: str, now: datetime, *, tz: tzinfo | None = None) -> tuple[datetime, datetime] | None:
    """``tomorrow``, ``friday evening``, ``tonight``, ``the 31st``: from when to when. None if it names a time of day, or is none of these."""
    try:
        text, local = re.sub(r"^(in|on|for) ", "", _clean(text)), now.astimezone(tz).replace(tzinfo=None)
        named = _day(text, local.date(), ahead=True, ordinals=True)
        part, rest = _part_of_day(named.rest if named else text)
        if not (named or part) or part == "noon" or rest.replace(",", " ").strip() not in ("", "the"):
            return None
        first, last = _PART_HOURS[part] if part else (0, 24)
        start = datetime.combine(named.date if named else local.date(), time(0))
        if part == "night" and local.hour < 5 and start.date() == local.date():
            first = 0  # the night that is going on, or the next one
        return _utc(start + timedelta(hours=first), tz), _utc(start + timedelta(hours=last), tz)
    except (ValueError, OverflowError, OSError):
        return None


# ------------------------------------------------------------------- again and again

_WORKDAYS = frozenset(range(5))
_DAY_GROUPS = {"weekday": _WORKDAYS, "workday": _WORKDAYS, "weekend": frozenset((5, 6))}
_LONGEST = timedelta(days=366)
_ORDINAL = re.compile(r"\b(?:on )?(?:the )?(?:(\d{1,2})(?:st|nd|rd|th)(?: day)?(?: or last day)?|last day)\b")
_SAME_WORDS = tuple((re.compile(pattern), words) for pattern, words in (
    (r"^(?:every |from )?mon(?:days?)?(?: (?:to|till|until|through) | ?- ?)fri(?:days?)?\b", "every weekday"),
    (r"^(?:on )?(?=[a-z]+days\b|weekends\b)", "every "), (r"\beach\b", "every"), (r"\beveryday\b", "every day"), (r"\bdaily\b", "every day"), (r"\bhourly\b", "every hour"), (r"\bweekly\b", "every week"),
    (r"\bmonthly\b", "every month"), (r"\bevery other (?=(?:mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:days?)?\b)", "every 2 weeks on "),
    (r"\bevery other\b", "every 2"), (r"\bevery half(?: an?)? hour\b", "every 30 minutes"),
    (r"\bevery (?=(?:minute|hour|day|week|month)\b)", "every 1 "),
    (rf"\bevery (?=(?:{'|'.join(_PARTS)})\b)", "every 1 day "),
    (r"\bevery ((?:\d{1,2}(?:st|nd|rd|th)|last)(?: day)?) of the month\b", r"every 1 month on the \1"),
    (r"\b(\d{1,2}(?:st|nd|rd|th)|last day) of every 1 month\b", r"\1 every 1 month"),
))


@dataclass(frozen=True, slots=True)
class Repeat:
    """A rhythm: every so many minutes, or at ``at`` every so many days, on some weekdays, or on one day of each month.

    ``str`` gives words that ``parse_repeat`` reads back. A month without that day has it on its last one, and the next month is right
    again. A time that the clocks skip in spring comes an hour later that day, one that they show twice in autumn comes the first time.
    """

    minutes: int = 0
    days: int = 0
    weekdays: frozenset[int] = frozenset()
    month_day: int = 0
    at: time = DEFAULT_TIME

    def __str__(self) -> str:
        if self.minutes:
            number, unit = (self.minutes // 60, "hour") if self.minutes % 60 == 0 else (self.minutes, "minute")
            return f"every {unit}" if number == 1 else f"every {number} {unit}s"
        if self.month_day:
            ending = {1: "st", 2: "nd", 3: "rd", 21: "st", 22: "nd", 23: "rd"}.get(self.month_day, "th")
            day = "last day" if self.month_day == 31 else f"{self.month_day}{ending}" + (" or last day" if self.month_day > 28 else "")
            words = f"month on the {day}"
        elif self.weekdays == _WORKDAYS:
            words = "weekday"
        elif self.weekdays:
            *names, last = [_WEEKDAYS[i] for i in sorted(self.weekdays)]
            words = f"{', '.join(names)} and {last}" if names else last
        else:
            words = "day" if self.days == 1 else f"{self.days // 7} weeks" if self.days % 7 == 0 else f"{self.days} days"
        return f"every {words} at {self.at:%H:%M}"

    def on_or_after(self, day: date, tz: tzinfo | None = None) -> datetime:
        while (self.weekdays and day.weekday() not in self.weekdays) or (
                self.month_day and day.day != min(self.month_day, monthrange(day.year, day.month)[1])):
            day += timedelta(days=1)
        return _utc(datetime.combine(day, self.at), tz)

    def last_and_next(self, due: datetime, now: datetime, *, tz: tzinfo | None = None) -> tuple[datetime, datetime]:
        """``due`` is one of the series, and not after ``now``: the last one up to ``now``, and the first one after it."""
        if self.minutes:
            step = timedelta(minutes=self.minutes)
            due += (now - due) // step * step
            return due, due + step
        while (following := self.on_or_after(due.astimezone(tz).date() + timedelta(days=self.days or 1), tz)) <= now:
            due = following
        return due, following


def parse_repeat(text: str, now: datetime, *, start: str | None = None, tz: tzinfo | None = None) -> tuple[Repeat, datetime] | None:
    """``every day at 9``, ``every weekday 8:30``, ``every mon and thu 18:00``, ``every 2 hours``, ``every month on the 1st at 10``.

    The rhythm, and when it comes for the first time, which is after ``now``. ``start`` is that time in words, if it is said apart from the
    rhythm: the time of day and the day it counts from are taken from there. None if it is not a rhythm, or if anything else is in it.
    """
    try:
        text = _clean(text)
        if start is not None:
            start = re.sub(r"^(?:(?:in|on|for) |now$)", "", _clean(start))
        for pattern, words in _SAME_WORDS:
            text = pattern.sub(words, text)
        before, every, rhythm = text.partition("every ")
        if not every and start is not None:
            return parse_repeat(f"every {text}", now, start=start, tz=tz) if text else None
        return _repeat(rhythm, before, start or "", now, tz) if every else None
    except (ValueError, OverflowError, OSError):
        return None


def _weekdays(word: str) -> frozenset[int] | None:
    for name in (word, word.removesuffix("s")):
        if name in _DAY_GROUPS:
            return _DAY_GROUPS[name]
        if (day := _name(name, _WEEKDAYS)) is not None:
            return frozenset((day,))
    return None


def _repeat(rhythm: str, before: str, start: str, now: datetime, tz: tzinfo | None) -> tuple[Repeat, datetime] | None:
    today = (local := now.astimezone(tz).replace(tzinfo=None)).date()
    minutes, days, month_day, weekdays = 0.0, 0, 0, frozenset[int]()
    while (match := _AMOUNT.match(rhythm)) and (unit := _UNITS.get(match[2])) in ("minutes", "hours"):
        minutes += float(match[1]) * (60 if unit == "hours" else 1)
        rhythm = rhythm[match.end():]
    if monthly := not minutes and re.match(r"1 month\b", rhythm) is not None:
        rhythm = rhythm.removeprefix("1 month")
    elif not minutes and (match := re.match(r"(\d{1,3}) ?(d|days?|w|weeks?)\b", rhythm)):
        days = int(match[1]) * (7 if match[2][0] == "w" else 1)
        rhythm = rhythm[match.end():]
    if not minutes and not monthly and days in (0, 7):
        named = re.sub("^ on ", "", rhythm)
        while (match := re.match(r"(?:[,&/\s]|\band\b)*([a-z]+)\b", named)) and (some := _weekdays(match[1])):
            weekdays |= some
            days, rhythm = 0, (named := named[match.end():])
        if len(weekdays) == 7:
            days, weekdays = 1, frozenset()
    if not (minutes or monthly or weekdays or 0 < days <= _LONGEST.days):
        return None

    # What is left says when: a time, a first day, or both.
    rest = f"{before} {rhythm}"
    if monthly:
        if match := _ORDINAL.search(rest) or _ORDINAL.search(start):
            month_day = int(match[1] or 31)
            rest, start = _ORDINAL.sub(" ", rest, count=1), _ORDINAL.sub(" ", start, count=1)
        if month_day > 31 or any(_name(word, _WEEKDAYS) is not None for word in re.findall("[a-z]+", f"{rest} {start}")):
            return None  # the first monday of a month is not possible
    if minutes and rest.strip() and not re.search(r"\b(from|starting|beginning|at)\b", rest):
        return None  # "every 2 hours today" would go on for ever
    rest = re.sub(r"\bfrom(?: at)?\b", "at", re.sub(r"\b(?:starting|beginning)\b", " ", rest))
    rest, start = (" ".join(part.split()).strip(" ,") for part in (rest, start))

    def begin(when: str) -> datetime | None:
        """On the wall. Without a day it is a time of today, also if that has passed."""
        if _amounts(when) or re.match(r"\d{4}-", when) or _day(when, today, ahead=True):
            if (wall := _wall(when, local)) is None and (due := _due(when, now, tz)):
                wall = due.astimezone(tz).replace(tzinfo=None)
            return wall
        wall = _wall(f"today {when}", local)
        # "every monday at midnight" may mean the night before it or the one after: better ask.
        return None if wall and (weekdays or month_day) and wall.date() != today else wall

    given = [part for part in (start, rest) if part]
    begins = [begin(part) for part in given]
    if None in begins:
        return None
    first = (begin(" ".join(given)) if len(given) == 2 else None) or (begins[0] if begins else None)
    if first and abs(first - local) > _LONGEST:
        return None
    if minutes:
        repeat = Repeat(minutes=max(1, round(minutes)))
        if repeat.minutes > _LONGEST / timedelta(minutes=1):
            return None
        due = _utc(first, tz) if first else now.astimezone(timezone.utc) + timedelta(minutes=repeat.minutes)
    else:
        day, at = (first.date(), first.time().replace(second=0, microsecond=0)) if first else (today, DEFAULT_TIME)
        if days == 7:
            days, weekdays = 0, frozenset((day.weekday(),))
        repeat = Repeat(days=days, weekdays=weekdays, month_day=(month_day or day.day) if monthly else 0, at=at)
        due = repeat.on_or_after(day, tz)
    return repeat, due if due > now else repeat.last_and_next(due, now, tz=tz)[1]


def parse_period(text: str, now: datetime, *, tz: tzinfo | None = None) -> tuple[datetime, datetime] | None:
    """``yesterday``, ``last week``, ``3 days ago``, ``monday``, ``december``, ``2026-12-14 to 2026-12-20``: from when to when.

    On the wide side, because people are not exact. None if it is not a time.
    """
    try:
        text, local = _clean(text), now.astimezone(tz).replace(tzinfo=None)
        period = _period(re.sub(r"^(in|on|from|since|during|the) ", "", text), local)
        if period and text.startswith("since "):
            period = period[0], max(period[1], local)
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
