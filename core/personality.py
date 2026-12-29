"""The ways Neuro can talk; ``/personality`` in Discord switches between them.

A personality is two pieces of the system prompt in ``core/persona.py``: who she is, and how she talks. Everything else is the same
for all of them: the output rules, her memories, her mood and the chat.

The default is below. The user's own are in ``memory/personalities.toml``, which is not in git, so that they stay on their PC::

    [pirate]
    who = "a retired pirate captain: loud, loyal, and full of stories."
    manner = "- Talk like an old sailor, but keep it easy to read."
    switched = "Arr, back on deck."

They are read once, so a new one needs a restart of the service and the bot.

Which one is on is in ``<memory_dir>/personality.json``, ``{"name"}``. The Discord bot writes it, and the brain reads it on every
turn, so a switch counts from the next message on. The history notes it with each reply (``core/history.py``).
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
import time
import tomllib

from core.features.persona_notes import retry_in_use

FILE_NAME = "personality.json"
OWN_FILE = Path(__file__).resolve().parents[1] / "memory" / "personalities.toml"
MOST = 25  # choices of a slash command in Discord
NAME_MAX_CHARS = 100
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
- Text-chat length: keep replies short and casual like texting a friend, roughly matching the user's length. For small talk or quick
  messages, a few words or one short line is enough—don't pad it into 2-3 sentences. Still keep what's needed to answer their question
  or keep the conversation going.
- Answer what was just said, and tease about that, not about the user's habits. Sometimes just answer, ask or agree.
  When the user is sad or serious, drop the jokes and be kind.""",
        switched="Back to my usual self.",
    ),
}


def read_own(path: Path) -> dict[str, Personality]:
    """The user's own personalities. One that is not complete is left out, and a broken file counts as none: she must still start."""
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        print(f"{path.name} is not used ({type(exc).__name__}): it cannot be read, or has a mistake in it", file=sys.stderr)
        return {}
    own: dict[str, Personality] = {}
    for number, (name, entry) in enumerate(raw.items(), 1):
        texts = [entry.get(key) for key in ("who", "manner", "switched")] if isinstance(entry, dict) else []
        if (name == DEFAULT or not 0 < len(name) <= NAME_MAX_CHARS or len(own) >= MOST - 1
                or not texts or not all(isinstance(text, str) and text.strip() for text in texts)):
            print(f"{path.name}: number {number} is left out: it needs a name of its own, who, manner and switched", file=sys.stderr)
            continue
        own[name] = Personality(*(text.strip() for text in texts))
    return own


PERSONALITIES.update(read_own(OWN_FILE))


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
