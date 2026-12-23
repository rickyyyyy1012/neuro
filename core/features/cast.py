"""Characters of a roleplay, each with a voice of its own. Pure text functions, used by the brain; no ``setup``.

The scenario names them, on lines of their own or all in one line (a Discord command has no line breaks)::

    Cast: Ana | 0123abcd  Cast: Bob | 4567ef

The model starts a reply with ``[as: Ana]``. That prefix is cut off before anyone sees or hears the reply; the name is
kept in the chat's history (``"as"``), so that the model still knows who said what.
"""

from __future__ import annotations

from collections.abc import Sequence
import re
from typing import NamedTuple

MAX_CHARACTERS = 8
NAME_MAX_CHARS = 40

_CAST = re.compile(
    r"\bcast:[ \t]*(?P<name>[^|\n\[\]]{1,%d}?)[ \t]*"
    r"(?:\|[ \t]*(?P<voice>[\w-]*)|(?=\n|$|\bcast:))" % NAME_MAX_CHARS,
    re.IGNORECASE,
)
_AS = re.compile(r"[ \t]*\[as:\s*([^\]\n]{1,60})\][ \t]*:?[ \t]*", re.IGNORECASE)


class Character(NamedTuple):
    name: str
    voice_id: str  # "" = the usual voice


def parse_cast(scenario: str) -> list[Character]:
    """The characters in a scenario, in order. The first one with a name wins."""
    found: dict[str, Character] = {}
    for match in _CAST.finditer(scenario):
        name = " ".join(match["name"].split())
        if name:
            found.setdefault(name.casefold(), Character(name, match["voice"] or ""))
    return list(found.values())[:MAX_CHARACTERS]


def without_voices(scenario: str) -> str:
    """The scenario for the prompt: voice ids mean nothing to the model."""
    return _CAST.sub(lambda match: f"Cast: {match['name'].strip()}", scenario)


def split_speaker(reply: str, cast: Sequence[Character]) -> tuple[Character | None, str]:
    """Who says a reply, and the reply without its ``[as: Name]``. A name that is not in the cast is nobody."""
    match = _AS.match(reply)
    wanted = " ".join(match[1].split()).casefold() if match else None
    character = next((c for c in cast if c.name.casefold() == wanted), None)
    return character, _AS.sub(" ", reply).strip()


def cast_block(cast: Sequence[Character]) -> str:
    names = ", ".join(character.name for character in cast)
    return (
        f"The cast: {names}. You play them all, except one the user plays. When one of them speaks, start the reply with\n"
        "[as: Name], using the name exactly as listed; it picks the voice and is not shown. One character per reply.\n"
        "Without the prefix you are the narrator. Make clear from the words who is speaking."
    )
