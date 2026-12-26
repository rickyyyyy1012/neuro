"""Finding short texts by their words, and with that what was said earlier (the tool ``search_history``). Pure functions.

BM25 over word stems, so that "exams" finds "exam", and a rare word counts more than a common one. A word that is not in
any text also matches one that is spelled almost like it, because people make typing mistakes. A text counts for a part of what its
neighbours say: in a chat a subject is seldom in one message alone.

Not by meaning: an embedding takes 8 ms, so a chat of 1000 messages would need 8 seconds. Instead the model can give other words
for the same thing.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Sequence
from datetime import datetime, timedelta
from difflib import get_close_matches
from functools import lru_cache
import math
import re
from typing import Any, NamedTuple

from core.history import one_line, parse_ts

K1, B = 1.2, 0.3  # of BM25. A small B: chat messages are all short, and a very short one is not better for it
NEIGHBOUR = 0.4  # what a word is worth that only the message before or after has
MISSPELT = 0.6
FUZZY_MIN_CHARS = 5  # shorter words have too many neighbours that mean something else
FUZZY_CUTOFF = 0.8

HITS_SHOWN = 8
ALONE_SHOWN = 20  # of a search without words: many short messages say more about a day than a few long ones
SHOWN_CHARS = 2600  # of all lines together
HIT_CHARS, NEAR_CHARS = 260, 140  # of a message that matches, and of the one before and after it
SAME_TALK = timedelta(hours=6)  # a message that is farther away is no answer to the other
IN_SIGHT = 0.4  # what a match is worth that the model sees in its prompt anyway

STOP_WORDS = frozenset("""
    a about am an and any are as at be been before but by can could did do does dont earlier for from get got had has have he her
    him his how i if im in into is it its just know like liked likes made make makes me much my no not of on one ones or our really said say
    she so some tell than that the their them then there they thing things think this to talk talked talking told too up us user
    want wanted wants was we were what when where which who why will with would yes you your
""".split())
_WORD = re.compile(r"\w+")
_WITH_APOSTROPHE = re.compile(r"\w+(?:['’]\w+)*")
_NOT_SAID = re.compile(r'/[a-z]|\[[^\]"]* reacted \S+ to your message: "')  # slash commands, and reactions that quote her


def words(text: str) -> list[str]:
    return _WORD.findall(text.casefold().replace("'", "").replace("’", ""))


@lru_cache(maxsize=20_000)
def stem(word: str) -> str:
    """A word without its ending: "studies", "studied" and "studying" are the same. Rough, and only right for English."""
    if len(word) < 3 or not word.isalpha():
        return word
    if len(word) == 3:
        return word[:-1] + "i" if word.endswith("y") else word  # as "keys" and "paying" end up
    if word.endswith(("ies", "ied")):
        word = word[:-3] + "y"
    elif word.endswith(("sses", "xes", "ches", "shes", "zes")):
        word = word[:-2]
    elif word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    for ending in ("ing", "ed"):
        rest = word.removesuffix(ending)
        if rest != word and len(rest) >= 3 and re.search("[aeiouy]", rest):
            word = rest[:-1] if rest[-1] == rest[-2] and rest[-1] not in "lsz" else rest
            break
    word = word.removesuffix("e") if len(word) > 3 else word
    return word[:-1] + "i" if word.endswith("y") and len(word) > 2 else word


def keywords(text: str) -> list[str]:
    """The stems that ``text`` is about, each once: none if it has nothing but common words."""
    return list(dict.fromkeys(stem(word) for word in words(text) if word not in STOP_WORDS))


def rank(query: str, texts: Sequence[str]) -> list[tuple[int, float]]:
    """The positions of the texts with a word of ``query``, each with its score, the best one first."""
    wanted = keywords(query) or list(dict.fromkeys(map(stem, words(query))))
    counts = [Counter(map(stem, words(text))) for text in texts]
    where: defaultdict[str, list[int]] = defaultdict(list)
    for i, count in enumerate(counts):
        for word in count:
            where[word].append(i)
    average = sum(count.total() for count in counts) / max(len(counts), 1) or 1.0

    own: list[dict[int, float]] = []  # for each word that is wanted: position -> score
    for word in wanted:
        found = {word: 1.0} if word in where else {}
        if not found and len(word) >= FUZZY_MIN_CHARS:
            found = dict.fromkeys(get_close_matches(word, where, n=3, cutoff=FUZZY_CUTOFF), MISSPELT)
        scores: dict[int, float] = {}
        for match, weight in found.items():
            rarity = math.log(1 + (len(texts) - len(where[match]) + 0.5) / (len(where[match]) + 0.5))
            for i in where[match]:
                times = counts[i][match]
                often = times * (K1 + 1) / (times + K1 * (1 - B + B * counts[i].total() / average))
                scores[i] = max(scores.get(i, 0.0), weight * rarity * often)
        own.append(scores)
    total = {i: 0.0 for scores in own for i in scores}
    for i in total:
        for scores in own:
            total[i] += max(scores.get(i, 0.0), NEIGHBOUR * max(scores.get(i - 1, 0.0), scores.get(i + 1, 0.0)))
    return sorted(total.items(), key=lambda item: -item[1])


# ------------------------------------------------------------------ the chats


class _Said(NamedTuple):
    chat: int
    at: datetime
    who: str
    text: str


def _part(text: str, wanted: Collection[str], limit: int) -> str:
    """At most ``limit`` characters of ``text``, around the first word that is wanted."""
    if len(text) <= limit:
        return text
    first = next((match.start() for match in _WITH_APOSTROPHE.finditer(text)
                  if any(stem(word) in wanted for word in words(match[0]))), 0)
    start = max(0, min(first - limit // 3, len(text) - limit))
    return ("…" if start else "") + one_line(text[start:], limit) + ("…" if start + limit < len(text) else "")


def _telling(texts: Sequence[str]) -> list[tuple[int, float]]:
    """For a search without words: the texts that say the most, by how many words they have and how rare those are."""
    stems = [set(keywords(text)) for text in texts]
    common = Counter(word for found in stems for word in found)
    return [(i, sum(common[word] ** -0.5 for word in found)) for i, found in enumerate(stems) if found]


def search_chats(
    chats: Sequence[tuple[str, Sequence[dict[str, str]]]], query: str, period: tuple[datetime, datetime] | None, now: datetime,
    *, in_sight: int,
) -> dict[str, Any]:
    """What was said about ``query`` in ``period``, each match with the messages around it, the oldest first.

    ``chats``: titles, and entries as from ``ChatHistory.load_entries``. The first one is going on, and the model sees its last
    ``in_sight`` messages already. Without a query and a period it is what was said just before those.
    """
    everything = [
        _Said(number, at, "you" if entry["role"] == "assistant" else "user", " ".join(entry["content"].split()))
        for number, (_title, entries) in enumerate(chats) for entry in entries
        if (at := parse_ts(entry["ts"])) and not (entry["role"] == "user" and _NOT_SAID.match(entry["content"]))
    ]
    texts = [message.text for message in everything]
    going_on = sum(message.chat == 0 for message in everything)
    hidden = max(0, going_on - in_sight)
    note = ""
    if words(query):
        ranked = rank(query, texts)
    elif period:
        ranked = _telling(texts)
    else:
        ranked = [(i, 1.0) for i in range(max(0, hidden - ALONE_SHOWN), hidden)]
    if period:
        then = [(i, score) for i, score in ranked if period[0] <= everything[i].at < period[1]]
        if not then and ranked and words(query):
            note = "Not said then. This is from other times."
        else:
            ranked = then

    def value(item: tuple[int, float]) -> tuple[float, int]:
        i, score = item
        months = max(now - everything[i].at, timedelta(0)) / timedelta(days=30)
        return score * (0.8 + 0.2 * 0.5 ** months) * (IN_SIGHT if hidden <= i < going_on else 1.0), i

    def together(i: int, other: int) -> bool:
        one, two = everything[i], everything[other]
        return one.chat == two.chat and abs(one.at - two.at) <= SAME_TALK

    wanted = {stem(word) for word in words(query)}
    lines: dict[int, str] = {}
    shown: set[str] = set()
    room = SHOWN_CHARS
    around = ((0, HIT_CHARS), (-1, NEAR_CHARS), (1, NEAR_CHARS)) if words(query) else ((0, NEAR_CHARS),)
    for i, _score in sorted(ranked, key=value, reverse=True):
        if len(shown) == (HITS_SHOWN if words(query) else ALONE_SHOWN) or room <= 0:
            break
        if texts[i].casefold() in shown:  # said again and again, such as a greeting
            continue
        shown.add(texts[i].casefold())
        for near, limit in ((i + away, limit) for away, limit in around):
            if near == i or (0 <= near < len(texts) and near not in lines and together(near, i)):
                room += len(lines.get(near, ""))
                lines[near] = f"{everything[near].who}: {_part(texts[near], wanted, limit)}"
                room -= len(lines[near])

    talks: list[list[int]] = []
    for i in sorted(lines):
        if talks and talks[-1][-1] == i - 1 and together(i - 1, i):
            talks[-1].append(i)
        else:
            talks.append([i])
    excerpts = [
        {"at": f"{everything[talk[0]].at.astimezone():%A %Y-%m-%d %H:%M}",
         **({"chat": chats[everything[talk[0]].chat][0]} if everything[talk[0]].chat else {}), "lines": [lines[i] for i in talk]}
        for talk in sorted(talks, key=lambda talk: everything[talk[0]].at)
    ]
    if not excerpts:
        note = "Nothing earlier matches. Say so: searching again will not help."
    return {"excerpts": excerpts, "matches": len(ranked), **({"note": note} if note else {})}
