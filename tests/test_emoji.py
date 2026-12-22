"""Phase 7a.6: emoji are shown in text but never spoken."""

from __future__ import annotations

import pytest

from core.emoji import is_emoji, strip_emoji

FAMILY = "\U0001f468\u200d\U0001f469\u200d\U0001f467"


@pytest.mark.parametrize(
    ("text", "spoken"),
    [
        ("hello \U0001f44b world", "hello world"),
        ("Nice \U0001f44d\U0001f3fd.", "Nice."),
        ("\u2764\ufe0f you", "you"),
        (f"the {FAMILY} left", "the left"),
        ("\U0001f1ec\U0001f1e7", ""),
        ("[sigh] fine \U0001f644", "[sigh] fine"),
        ("20\u00b0C, 5\u20ac\u2122 \u2014 ok\u2026", "20\u00b0C, 5\u20ac\u2122 \u2014 ok\u2026"),  # not emoji
        ("two  spaces", "two  spaces"),  # nothing to strip: left alone
    ],
)
def test_strip_emoji(text: str, spoken: str) -> None:
    assert strip_emoji(text) == spoken


def test_is_emoji() -> None:
    assert is_emoji("\U0001f44d") and is_emoji("\u2764\ufe0f") and is_emoji(FAMILY)
    assert not any(is_emoji(text) for text in ("", "ok", ":thumbsup:", "ok \U0001f44d"))
