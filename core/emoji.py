"""Emoji detection for speech (TTS must not read them out) and for the bot's reactions.

Matches by code point range rather than by Unicode category: category ``So`` also holds
characters that belong in speech, such as the degree sign in "20°C".
"""

from __future__ import annotations

import re

_EMOJI = re.compile(
    "[^\\w\\s#*]\ufe0f"  # any symbol explicitly shown as an emoji, e.g. a double exclamation mark
    "|["
    "\U0001f000-\U0001faff"  # pictographs, flags, skin tones
    "\u2600-\u27bf"  # misc symbols, dingbats
    "\u2b00-\u2bff"  # stars, squares
    "\u231a\u231b\u23e9-\u23fa"  # clocks, media buttons
    "\ufe0e\ufe0f\u200d\u20e3"  # variation selectors, joiner, keycap
    "\U000e0020-\U000e007f"  # tag characters (regional flags)
    "]"
)


def strip_emoji(text: str) -> str:
    """Text without emoji and the gaps they leave; text that has none is returned unchanged."""
    stripped = _EMOJI.sub("", text)
    if stripped == text:
        return text
    stripped = re.sub(r"[ \t]{2,}", " ", stripped)
    return re.sub(r"[ \t]+([.,!?;:…])", r"\1", stripped).strip()


def is_emoji(text: str) -> bool:
    """True if the text is made of emoji only."""
    return bool(text) and not strip_emoji(text)
