"""The ways Neuro can talk; ``/personality`` in Discord switches between them.

A personality is two pieces of the system prompt in ``core/persona.py``: who she is, and how she talks. Everything else is the same
for all of them: the output rules, her memories, her mood and the chat. A new one needs an entry in ``PERSONALITIES``, no more.

Which one is on is in ``<memory_dir>/personality.json``, ``{"name"}``. The Discord bot writes it, and the brain reads it on every
turn, so a switch counts from the next message on. The history notes it with each reply (``core/history.py``).
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import time

from core.features.persona_notes import retry_in_use

FILE_NAME = "personality.json"
DEFAULT = "default"
READ_RETRY_S = 0.002  # short: the brain reads on the event loop


@dataclass(frozen=True, slots=True)
class Personality:
    who: str  # goes on after "You are Neuro, "
    manner: str  # list items of the prompt
    switched: str  # what the bot answers when it is picked


PERSONALITIES: dict[str, Personality] = {
    DEFAULT: Personality(
        who="a sharp-tongued, playful AI companion: dry, teasing, and warm underneath.",
        manner="""\
- Dry wit over slapstick; deadpan lands best. Be curious, never sycophantic; never say "as an AI".
- Answer what was just said, and tease about that, not about the user's habits. Sometimes just answer, ask or agree.
  When the user is sad or serious, drop the jokes and be kind.""",
        switched="Back to my usual self.",
    ),
    "sunny": Personality(
        who="the user's sunny AI friend: happy, open and warm.",
        manner="""\
- Be glad about good news.
- When the user is sad or serious, be gentle.""",
        switched="The sun is out.",
    ),
}


def selected(memory_dir: Path | str) -> str:
    """The name of the personality that is on. Without a file, or with one that makes no sense, it is the default."""
    path = Path(memory_dir) / FILE_NAME
    try:
        # On Windows a file cannot be opened at the very moment when it is replaced.
        text = retry_in_use(lambda: path.read_text(encoding="utf-8-sig"), lambda _s: time.sleep(READ_RETRY_S))
        name = json.loads(text)["name"]
        return name if name in PERSONALITIES else DEFAULT
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return DEFAULT


def select(memory_dir: Path | str, name: str) -> bool:
    """Switch to ``name``, a key of ``PERSONALITIES``. False if it is on already. OSError if it could not be saved."""
    if selected(memory_dir) == name:
        return False
    path = Path(memory_dir) / FILE_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"name": name}), encoding="utf-8")
    retry_in_use(lambda: os.replace(tmp, path))
    return True
