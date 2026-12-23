"""What the bot does with single Discord messages: cut and send them, read attachments, mark whose words they are."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

import discord

log = logging.getLogger("discord_bot")

MESSAGE_LIMIT = 2000  # Discord's cap for one message
MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_MIMES = ("image/png", "image/jpeg", "image/webp")
THREAD_TYPES = (
    discord.ChannelType.public_thread, discord.ChannelType.private_thread, discord.ChannelType.news_thread
)
NO_THREAD = "I couldn't create a thread here. Check my Create Public Threads permission."
SERVICE_DOWN = "The companion service isn't reachable right now. Try again in a moment."


def split_message(text: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    """Cut text into sendable pieces, at a newline or space where there is one."""
    pieces: list[str] = []
    text = text.strip()
    while len(text) > limit:
        cut = max(text.rfind("\n", 0, limit), text.rfind(" ", 0, limit))
        if cut < limit // 2:
            cut = limit
        pieces.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return [*pieces, text] if text else pieces


async def send(target: Any, text: str, posted: list[Any] | None = None) -> bool:
    """Post to a channel or thread. A Discord failure is logged and returns False.

    The messages that were posted are added to ``posted``.
    """
    try:
        for piece in split_message(text):
            message = await target.send(piece)
            if posted is not None:
                posted.append(message)
    except discord.HTTPException as exc:  # includes Forbidden (403) and server errors (5xx)
        log.error("Discord refused a message (HTTP %s)", exc.status)
        return False
    except (OSError, asyncio.TimeoutError) as exc:
        log.error("could not reach Discord (%s)", type(exc).__name__)
        return False
    return True


def image_mime(attachment: Any) -> str | None:
    mime = str(attachment.content_type or "").split(";")[0].strip().lower()
    return mime if mime in IMAGE_MIMES else None


async def read_attachments(attachments: list[Any]) -> tuple[tuple[bytes, str] | None, list[str]]:
    """The first usable image (a turn carries one), and a text note for everything else."""
    image: tuple[bytes, str] | None = None
    notes: list[str] = []
    for attachment in attachments:
        mime = image_mime(attachment)
        if mime and image is None and attachment.size <= MAX_IMAGE_BYTES:
            try:
                image = (await attachment.read(), mime)
                continue
            except (discord.DiscordException, OSError) as exc:
                log.error("could not download an attachment (%s)", type(exc).__name__)
        notes.append(f"[attachment: {attachment.filename}]")
    return image, notes


def terminal_prefix(owner_name: str) -> str:
    """Marks a line the owner typed in the terminal (the bot account posts it for them)."""
    return f"**{owner_name} (terminal)** — "


def voice_prefix(name: str) -> str:
    """Marks a line someone said in the call (posted by the bot account)."""
    return f"**{name} (voice):** "


_POSTED_FOR = re.compile(r"\*\*(.+?) (?:\(terminal\)\*\* — |\(voice\):\*\* )(.*)", re.DOTALL)


def posted_for(content: str) -> tuple[str, str] | None:
    """Whose words a message of the bot account is, and the words, if it only repeats what someone said."""
    match = _POSTED_FOR.match(content)
    return (match[1], match[2]) if match else None


def is_thread(channel: Any) -> bool:
    return getattr(channel, "type", None) in THREAD_TYPES
