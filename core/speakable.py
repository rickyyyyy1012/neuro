"""A written reply as something that can be said aloud.

A reply to a typed message can have lines, a short list, a link or code (``core.brain.WRITTEN_SOURCES``), and with the bot in a call the
voice says it too. Text on one line, as every spoken reply is, comes back as it was, vocal cues included.
"""

from __future__ import annotations

import re

CODE_SPOKEN = "The code is in the chat."
_CODE = re.compile(r"```.*?(?:```|$)", re.DOTALL)
_NAMED_LINK = re.compile(r"\[([^\]\n]+)\]\(<?https?://[^)\s]+\)")
_LINK = re.compile(r"<?https?://(?:www\.)?([^\s/<>?#]+)[^\s<>]*>?")
_BULLET = re.compile(r"^\s*(?:[-*•]|#{1,6})\s+")
_MARKS = re.compile(r"\*\*|__|`")


def _host(match: re.Match[str]) -> str:
    """Only where the link goes; a full stop after it is one of the sentence."""
    end = match[0][-1]
    return match[1].rstrip(".,!?;:)") + (end if end in ".,!?;:" else "")


def speakable(text: str) -> str:
    """One text without marks, with a full stop where a line ended without any. Code is only mentioned, and a link is its site."""
    text = _CODE.sub(f"\n{CODE_SPOKEN}\n", text)
    text = _LINK.sub(_host, _NAMED_LINK.sub(r"\1", text))
    lines = [line for raw in text.split("\n") if (line := _MARKS.sub("", _BULLET.sub("", raw)).strip())]
    if len(lines) < 2:
        return "".join(lines)
    return " ".join(line if line[-1] in ".!?…:;,\"”)]" else f"{line}." for line in lines[:-1]) + f" {lines[-1]}"
