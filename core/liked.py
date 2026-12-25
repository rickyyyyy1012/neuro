"""Which replies of Neuro's the owner liked.

An emoji on one of her messages arrives as a line of text (``CompanionBrain.note_reaction``). One of ``LIKES`` keeps the exchange, what
the owner said and what she answered, in ``memory/liked.json`` (``Learned.liked``), ``DISLIKES`` takes it out again. Any other emoji is
only for the nightly reflection. Not kept: a message of hers that answered nothing, and what she had from a web page.

They are not in the prompt. As examples of the right tone, with "never say these words again", they made her say one of them again,
slightly changed, in one of two made-up turns.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import re
from typing import Any

from core.history import one_line
from core.personality import DEFAULT

LIKES = frozenset("👍👏🔥💯😂🤣😆😹😍🥰❤♥🧡💛💚💙💜🤎🖤🤍🩷🩵🩶💖")
DISLIKES = frozenset("👎")
_VARIANT = re.compile("[\ufe0e\ufe0f\U0001f3fb-\U0001f3ff]")  # shown as an emoji or as text, and the skin tones
_REACTION = re.compile(r'\[[^"]*? reacted (\S+) to your message: "(.*)"\]', re.DOTALL)
CUT_AT_LEAST = 100  # the bot cuts a long message, so the beginning is enough to find it if there is this much of it
KEPT_CHARS = 300  # of each side


def read_reaction(text: str) -> tuple[str, str]:
    """The emoji without its variants, and the message it is on; empty if this is no reaction."""
    found = _REACTION.fullmatch(text)
    return (_VARIANT.sub("", found[1]), found[2]) if found else ("", "")


def find_exchange(entries: Sequence[Mapping[str, Any]], message: str) -> dict[str, str] | None:
    """The latest exchange in which she said this, as it is kept. The ``entries`` of the chat have no vocal cues in them any more."""
    wanted = one_line(message, len(message))
    for number in range(len(entries) - 1, 0, -1):
        entry = entries[number]
        said = one_line(entry["content"], len(entry["content"]))
        if entry["role"] != "assistant" or not (said == wanted or (len(wanted) >= CUT_AT_LEAST and said.startswith(wanted))):
            continue
        before = number - 1
        while before >= 0 and read_reaction(entries[before]["content"])[0]:
            before -= 1
        asked = entries[before] if before >= 0 else {}
        if asked.get("role") != "user" or asked["content"].startswith("/") or not said or entry.get("web"):
            return None
        return {
            "ts": entry["ts"], "personality": entry.get("personality", DEFAULT),
            "user": one_line(asked["content"], KEPT_CHARS), "neuro": one_line(said, KEPT_CHARS),
        }
    return None
