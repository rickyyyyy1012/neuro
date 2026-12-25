"""``core.text_search``: how ``search_history`` finds what was said. Made-up chats."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from core import text_search
from core.text_search import keywords, rank, search_chats, stem

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


def _entries(*messages: tuple[float, str, str]) -> list[dict[str, str]]:
    """(days ago, who, text)"""
    return [{"ts": (NOW - timedelta(days=days)).isoformat(), "role": role, "content": text} for days, role, text in messages]


CHAT = _entries(
    (30, "user", "i have a biology exam in january"), (29.99, "assistant", "Then open the book."),
    (9, "user", "ugh i was studying for the exam all day"), (8.999, "assistant", "How many chapters are left?"),
    (8.998, "user", "three, and the one about cells is awful"),
    (3, "user", "made ramen from scratch"), (2.999, "assistant", "And, did it work?"), (2.998, "user", "my sister loved it, she wants the recipe"),
    (1, "user", "good night"), (0.5, "user", "good night"),
)


def _find(query: str, period: tuple[float, float] | None = None, *, in_sight: int = 0, chats: Any = None) -> dict[str, Any]:
    then = (NOW - timedelta(days=period[0]), NOW - timedelta(days=period[1])) if period else None
    return search_chats(chats or [("", CHAT)], query, then, NOW, in_sight=in_sight)


def _lines(found: dict[str, Any]) -> list[str]:
    return [line for excerpt in found["excerpts"] for line in excerpt["lines"]]


def test_word_forms() -> None:
    for forms in (("study", "studies", "studied", "studying"), ("exam", "exams"), ("run", "running"), ("love", "loved", "loving"), ("box", "boxes")):
        assert len({stem(word) for word in forms}) == 1
    assert len({stem(word) for word in ("bus", "this", "is", "glass", "2d6", "caf\u00e9")}) == 6
    assert keywords("What did I say about the EXAMS?") == ["exam"] and keywords("you and me") == []


def test_several_words_count_more_than_one_and_rare_ones_more_than_common_ones() -> None:
    texts = ["tea", "tea again", "tea with the dentist", "the dentist called", "more tea", "nothing"]
    assert [i for i, _ in rank("dentist tea", texts)][:2] == [2, 3] and 5 not in dict(rank("dentist tea", texts))
    assert [i for i, _ in rank("the", ["the end", "an end"])] == [0]  # nothing but a common word: that one then


def test_a_word_in_the_next_message_counts_too() -> None:
    texts = ["how was the exam", "terrible, all about cells", "ok", "the exam", "ok", "cells"]
    assert rank("exam cells", texts)[0][0] in (0, 1)


def test_typing_mistakes() -> None:
    assert [i for i, _ in rank("tomorrow", ["see you tommorow", "see you"])] == [0]
    assert rank("cat", ["car"]) == []


def test_a_message_comes_with_its_neighbours_date_and_speaker() -> None:
    found = _find("studied exam")
    assert found["matches"] == 2 and "note" not in found
    assert found["excerpts"][-1]["lines"] == ["user: ugh i was studying for the exam all day", "you: How many chapters are left?"]
    at = NOW - timedelta(days=9)
    assert found["excerpts"][-1]["at"] == f"{at.astimezone():%A %Y-%m-%d %H:%M}"
    assert [e["lines"][0][:11] for e in found["excerpts"]] == ["user: i hav", "user: ugh i"]  # the oldest first


def test_only_what_was_said_then() -> None:
    assert _lines(_find("exam", (14, 7)))[0] == "user: ugh i was studying for the exam all day"
    elsewhere = _find("exam", (2, 0))
    assert "other times" in elsewhere["note"] and elsewhere["matches"] == 2
    talk = _lines(_find("", (4, 2)))
    assert talk == ["user: made ramen from scratch", "you: And, did it work?", "user: my sister loved it, she wants the recipe"]
    busy = _entries(*((1 - n / 100, "user", f"thing number {n}") for n in range(60)))
    assert len(_lines(_find("", (2, 0), chats=[("", busy)]))) == text_search.ALONE_SHOWN
    assert "will not help" in _find("", (60, 50))["note"] and "will not help" in _find("football")["note"]


def test_what_the_model_sees_already_comes_last(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(text_search, "HITS_SHOWN", 1)
    chat = _entries((5, "user", "the exam went well"), (4, "user", "bye"), (0, "user", "what did i say about the exam"))
    assert _lines(_find("exam", chats=[("", chat)], in_sight=1)) == ["user: the exam went well"]


def test_without_words_and_time_it_is_what_was_said_just_before() -> None:
    lines = _lines(_find("", in_sight=2))
    assert lines[-1] == "user: my sister loved it, she wants the recipe" and "good night" not in " ".join(lines)
    assert _find("", in_sight=50)["excerpts"] == []


def test_other_chats_are_named_and_repeated_messages_shown_once() -> None:
    found = _find("exam night", chats=[("", CHAT), ("Study group", _entries((2, "user", "exam on monday")))])
    assert [e.get("chat") for e in found["excerpts"]].count("Study group") == 1
    assert _lines(found).count("user: good night") == 1


def test_commands_and_reactions_are_not_something_that_was_said() -> None:
    chat = _entries((3, "user", "/remind in duration=5m text=exam"), (2, "user", '[Sam reacted \u2764\ufe0f to your message: "Good luck with the exam"]'),
                    (1, "user", "[sigh] the exam"))
    assert _lines(_find("exam", chats=[("", chat)])) == ["user: [sigh] the exam"]


def test_the_result_is_short() -> None:
    chat = _entries(*((n, "user", f"{'word ' * 100}exam{n} exam {'more ' * 100}") for n in range(50)))
    found = _find("exam", chats=[("", chat)])
    lines = _lines(found)
    assert found["matches"] == 50 and all("exam" in line and len(line) < 280 for line in lines)
    assert sum(map(len, lines)) < text_search.SHOWN_CHARS + 300
    assert search_chats([("", [])], "exam", None, NOW, in_sight=30)["excerpts"] == []
