"""What the bot does with single Discord messages: cut and send them, read attachments, mark whose words they are."""

from __future__ import annotations

import asyncio
import codecs
import logging
from pathlib import PurePath
import re
from typing import Any
import uuid

import aiohttp
import discord
from yarl import URL

log = logging.getLogger("discord_bot")

MESSAGE_LIMIT = 2000  # Discord's cap for one message
MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_MIMES = ("image/png", "image/jpeg", "image/webp")
MAX_IMAGE_SIDE = 1600  # pixels of a picture that Discord makes smaller for us
TEXT_MIMES = ("application/json", "application/xml", "application/javascript", "application/toml", "application/x-yaml")
TEXT_SUFFIXES = (".txt", ".md", ".log", ".csv", ".json", ".toml", ".yaml", ".yml", ".ini", ".cfg", ".py", ".js", ".ts", ".tsx",
                 ".rs", ".c", ".h", ".cpp", ".cs", ".java", ".html", ".css", ".xml", ".sql", ".sh", ".ps1", ".bat")
MAX_TEXT_FILE_BYTES = 512 * 1024
TEXT_FILE_CHARS = 8000  # of a text file, about 2,000 tokens: it stays in the prompt for as long as the message does
DOWNLOAD_TIMEOUT_S = 20.0
THREAD_TYPES = (
    discord.ChannelType.public_thread, discord.ChannelType.private_thread, discord.ChannelType.news_thread
)
NO_THREAD = "I couldn't create a thread here. Check my Create Public Threads permission."
NETWORK_ERRORS = (OSError, asyncio.TimeoutError, aiohttp.ClientError, discord.DiscordServerError)  # may work a moment later
SEND_RETRIES_S = (1.0, 2.0, 5.0, 10.0, *[20.0] * 9)  # pauses; an outage of over 3 minutes costs the message
FENCE = "```"  # begins and ends a code block
SEND_TIMEOUT_S = 30.0  # discord.py has none of its own: on a half-dead connection one message would hold up all others for minutes
SERVICE_DOWN = "The companion service isn't reachable right now. Try again in a moment."


def _open_fence(piece: str) -> int | None:
    """Where the code block begins that is still open at the end of ``piece``."""
    marks = [mark.start() for mark in re.finditer(FENCE, piece)]
    return marks[-1] if len(marks) % 2 else None


def split_message(text: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    """Cut text into sendable pieces, at a newline or space where there is one.

    A code block stays whole if it fits into one message. A longer one is closed at the cut and opened again after it.
    """
    pieces: list[str] = []
    text = text.strip()
    while len(text) > limit:
        room = limit - len(FENCE) - 1 if FENCE in text else limit  # to close a block
        cut = max(text.rfind("\n", 0, room), text.rfind(" ", 0, room))
        if cut < room // 2:
            cut = room
        start = _open_fence(text[:cut])
        if start:  # not at the very beginning: there is something to post before the block
            end = text.find(FENCE, start + len(FENCE))
            if start >= room // 2 or 0 <= end <= start + limit - len(FENCE):
                cut, start = start, None
        if start is None:
            pieces.append(text[:cut].rstrip())
            text = text[cut:].lstrip()
            continue
        if (line_end := text.rfind("\n", 0, room)) >= room // 2:  # code is cut between its lines
            cut = line_end
        opening = re.match(r"`{3}[\w+#.-]{0,20}(?=\n)", text[start:])
        pieces.append(f"{text[:cut].rstrip()}\n{FENCE}")
        text = f"{opening[0] if opening else FENCE}\n{text[cut:].removeprefix(chr(10))}"  # its indentation stays
    return [*pieces, text] if text else pieces


async def _post(target: Any, piece: str, **options: Any) -> Any:
    """Post one message, and again while the network or Discord is away: the answer exists only here.

    Discord drops a second message with the same ``nonce`` within a few minutes, so one that did arrive is not there twice.
    """
    nonce = uuid.uuid4().hex[:25]  # Discord's limit
    for pause in SEND_RETRIES_S:
        try:
            async with asyncio.timeout(SEND_TIMEOUT_S):
                return await target.send(piece, nonce=nonce, **options)
        except NETWORK_ERRORS as exc:
            log.warning("could not post a message (%s), trying again in %g s", type(exc).__name__, pause)
            await asyncio.sleep(pause)
    async with asyncio.timeout(SEND_TIMEOUT_S):
        return await target.send(piece, nonce=nonce, **options)


async def send(target: Any, text: str, posted: list[Any] | None = None, *, no_previews: bool = False) -> bool:
    """Post to a channel or thread. A Discord failure that does not go away is logged and returns False.

    The messages that were posted are added to ``posted``. With ``no_previews`` Discord does not open the links in the text.
    """
    options = {"suppress_embeds": True} if no_previews else {}
    try:
        for piece in split_message(text):
            message = await _post(target, piece, **options)
            if posted is not None:
                posted.append(message)
    except discord.HTTPException as exc:  # includes Forbidden (403) and server errors (5xx)
        log.error("Discord refused a message (HTTP %s)", exc.status)
        return False
    except (OSError, asyncio.TimeoutError, aiohttp.ClientError) as exc:
        log.error("could not reach Discord (%s)", type(exc).__name__)
        return False
    return True


def image_mime(attachment: Any) -> str | None:
    mime = str(attachment.content_type or "").split(";")[0].strip().lower()
    return mime if mime in IMAGE_MIMES else None


def _is_picture(attachment: Any) -> bool:
    return str(attachment.content_type or "").lower().startswith("image/")


def _is_text(attachment: Any) -> bool:
    kind = str(attachment.content_type or "").split(";")[0].strip().lower()
    return kind.startswith("text/") or kind in TEXT_MIMES or PurePath(attachment.filename).suffix.lower() in TEXT_SUFFIXES


async def _picture(attachment: Any) -> tuple[bytes, str] | None:
    """A picture that the model can see. One that is too large, or in another format, comes smaller from Discord."""
    mime = image_mime(attachment)
    if mime and attachment.size <= MAX_IMAGE_BYTES:
        return await attachment.read(), mime
    width, height = attachment.width or 0, attachment.height or 0
    if not attachment.proxy_url or not width or not height:
        return None
    scale = min(1.0, MAX_IMAGE_SIDE / max(width, height))
    url = URL(attachment.proxy_url).update_query(
        format="webp", width=str(max(1, round(width * scale))), height=str(max(1, round(height * scale)))
    )
    data, mime = await download(str(url))
    return (data, mime) if mime in IMAGE_MIMES and len(data) <= MAX_IMAGE_BYTES else None


async def download(url: str) -> tuple[bytes, str]:
    """A file from Discord's servers, and its type."""
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=DOWNLOAD_TIMEOUT_S)) as http:
        async with http.get(url, raise_for_status=True) as response:
            return await response.read(), response.content_type


def _decoded(data: bytes) -> str:
    """UTF-8, or the UTF-16 that some Windows programs write. That one starts with a mark of its own."""
    utf_16 = data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    return data.decode("utf-16" if utf_16 else "utf-8-sig", errors="replace")


async def _text_of(attachment: Any) -> str:
    text = _decoded(await attachment.read()).strip()
    left_out = len(text) - TEXT_FILE_CHARS
    return text[:TEXT_FILE_CHARS] + (f"\n[{left_out} more characters left out]" if left_out > 0 else "")


async def read_attachments(attachments: list[Any]) -> tuple[tuple[bytes, str] | None, list[str]]:
    """The first usable image (a turn carries one), the text of the first text file, and a note for everything else.

    The notes say what she cannot see, so that she does not make it up.
    """
    image: tuple[bytes, str] | None = None
    notes: list[str] = []
    has_text = False
    for attachment in attachments:
        name, why = attachment.filename, "you cannot open it"
        try:
            if _is_picture(attachment):
                why = "a picture you cannot see"
                if image is not None:
                    why = "another picture, but you can see only the first one of a message"
                elif (image := await _picture(attachment)) is not None:
                    continue
            elif _is_text(attachment) and not has_text and attachment.size <= MAX_TEXT_FILE_BYTES:
                notes.append(f"[attachment: {name}]\n{await _text_of(attachment)}")
                has_text = True
                continue
        except (discord.DiscordException, *NETWORK_ERRORS) as exc:
            log.error("could not download an attachment (%s)", type(exc).__name__)
            why = "the download failed, so you cannot see it"
        notes.append(f"[attachment: {name} ({why})]")
    return image, notes


def described(message: Any) -> list[str]:
    """What a message has besides words and files, as text: stickers, a poll, a forwarded message."""
    parts = [f"[sticker: {sticker.name}]" for sticker in message.stickers]
    if message.poll is not None:
        parts.append(f"[poll: {message.poll.question} | " + " | ".join(answer.text for answer in message.poll.answers) + "]")
    for forwarded in message.message_snapshots:
        files = "".join(f" [attachment: {attachment.filename}]" for attachment in forwarded.attachments)
        parts.append(f"[forwarded message: {forwarded.content}{files}]")
    return parts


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
