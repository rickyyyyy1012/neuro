"""Discord bot for the companion. Run: ``discord_bot\\.venv\\Scripts\\python -m discord_bot.bot``.

The bot has no brain of its own. It forwards messages from the ``[discord] channels`` to the companion
service, each channel into its own chat, and posts what the service broadcasts. ``Bridge`` holds that
logic without touching the gateway, so tests drive it with fakes; ``NeuroBot`` wires it to discord.py.

A roleplay (``/rp start``) is a thread with a chat of its own; ``discord_bot.rp`` remembers which. That the chat is
a roleplay is written in the chat itself, so the bot only has to send the right chat id. Messages in any
other thread are ignored.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
import logging
from pathlib import Path
import re
import shutil
import sys
from typing import Any
from urllib.parse import quote
import uuid

import discord
from discord import app_commands

from core.config import DEFAULT_CONFIG_PATH, load_config
from core.history import ROLEPLAY_TITLE_MAX_CHARS, SCENARIO_MAX_CHARS, SCENARIO_PREVIEW_CHARS, one_line
from core.process_control import BOT_LOCK_NAME, claim_single_instance, pid_file, stop_on_ctrl_break
from discord_bot.command_log import REPLY_KEY, CommandLog
from discord_bot.config import BotConfigError, DiscordConfig, load_discord_config, resolve_token
from discord_bot.features._registry import setup_features
from discord_bot.rp import REGISTRY_PATH, Entry, ThreadRegistry
from discord_bot.screen import ScreenCaptureError, capture_primary_png
from discord_bot.service_client import ServiceClient, ServiceUnavailable
from discord_bot.voice import VoiceController, VoiceError
from discord_bot.voice_follow import VoiceFollow
from discord_bot.voice_receive import VoiceReceiver
from discord_bot.watch import ScreenWatch

log = logging.getLogger("discord_bot")

INSTANCE_NAME = "neuro-chat-discord-bot"  # two bots would answer everything twice
CACHED_MESSAGES = 50  # discord.py keeps 1000 by default; what is not cached is fetched when needed
MESSAGE_LIMIT = 2000  # Discord's cap for one message
THREAD_NAME_LIMIT = 100
MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_MIMES = ("image/png", "image/jpeg", "image/webp")
REMEMBERED_REQUESTS = 200
CHATS_SHOWN = 15
REMEMBERED_MESSAGES = 20  # user messages the bot can still react to
REACTION_QUOTE_CHARS = 200  # how much of a reacted-to message is sent along
REPLY_QUOTE_CHARS = 300  # how much of a replied-to message is sent along
VOICE_SETTLE_S = 1.0  # discord.py updates its voice connection shortly after the gateway event
TYPING_TIMEOUT_S = 60.0  # "typing…" ends by then, also if the answer never comes
SCREENSHOT_TEXT = "Look at my screen."  # what /screenshot says when no text is given
SCREENSHOT_FAILED = "I couldn't take a screenshot. The bot's log says why."
SCREENSHOT_OWNER_ONLY = "Only my owner can show me the screen."
SCREENSHOT_NO_OWNER = "Screenshots are off until `owner_user_id` is set under [discord] in config.toml."
NOT_WHEN_HOSTED = "Not available in hosted mode."
SCREENSHOT_FAILED_NOTE = "[the screenshot could not be taken]"  # goes to the model instead of the image
THREAD_TYPES = (
    discord.ChannelType.public_thread, discord.ChannelType.private_thread, discord.ChannelType.news_thread
)
RP_ARCHIVE_MINUTES = 10080  # Discord archives a roleplay thread after a week of silence
RP_NOT_A_THREAD = "Not a roleplay thread."
RP_SCENARIO_SIZE = f"A scenario needs 1 to {SCENARIO_MAX_CHARS} characters."
NO_THREAD = "I couldn't create a thread here. Check my Create Public Threads permission."
IMPORT_FOOTER = "imported from terminal history"
SERVICE_DOWN = "The companion service isn't reachable right now. Try again in a moment."
ERROR_TEXT = {
    "busy": "Still answering the last messages. Try again in a moment.",
    "GeminiRateLimitError": "Rate limited by Gemini. Try again in a bit.",
    "MissingAPIKeyError": "No Gemini key is set up yet.",
}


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


async def take_screenshot() -> tuple[bytes, str] | None:
    """The owner's primary screen, or None (logged) if it cannot be captured."""
    try:
        return await asyncio.to_thread(capture_primary_png), "image/png"
    except ScreenCaptureError as exc:
        log.error("could not capture the screen (%s)", exc)
        return None


def is_thread(channel: Any) -> bool:
    return getattr(channel, "type", None) in THREAD_TYPES


class Bridge:
    """Routes between the mapped Discord channels and the companion service."""

    def __init__(self, config: DiscordConfig, service: Any, registry: ThreadRegistry | None = None) -> None:
        self.config = config
        self.service = service
        self.roleplays = registry or ThreadRegistry()  # thread id -> roleplay chat
        self.channel: Any | None = None  # the main channel (chat_channel_id); set once the bot is ready
        self.channels: dict[int, Any] = {}  # the other mapped channels, by id
        self.bot_user_id: int | None = None
        self._pending: OrderedDict[str, Any] = OrderedDict()  # request id of our own turn -> its channel
        self._messages: OrderedDict[str, Any] = OrderedDict()  # request id -> the user's message in Discord
        self._typing_tasks: dict[str, asyncio.Task[None]] = {}  # request id -> shows "typing…" in its channel
        self._done_events: dict[str, asyncio.Event] = {}  # request id -> set once the turn is answered
        self._logged_no_message = False
        self.voice = VoiceController(VoiceReceiver(config, self.on_speech))
        self.follow = VoiceFollow(config, self.voice, self.report_voice)
        self._reported_voice: tuple[bool, bool, int | None] = (False, False, None)  # what the service knows
        self._speech = 0  # counts spoken replies, so that a slow older one cannot cut off a newer one
        self._speech_tasks: set[asyncio.Task[None]] = set()
        self.watch = ScreenWatch(config.watch)
        self._watch_request: str | None = None  # the last turn /watch sent

    # ---------------------------------------------------- Discord -> service

    def _channel(self, channel_id: int) -> Any:
        return self.channels.get(channel_id, self.channel)

    def _speaker(self, user: Any) -> dict[str, Any]:
        return {"id": str(user.id), "name": user.display_name, "is_owner": user.id == self.config.owner_user_id}

    async def _send_turn(
        self, text: str, channel: Any, speaker: dict[str, Any], *, message: Any = None, chat_id: str | None = None,
        request_id: str | None = None, **extra: Any,
    ) -> bool:
        """Send one chat turn, into the channel's chat unless ``chat_id`` is given. The answer comes back to ``channel`` through ``on_event``."""
        # Remembered before sending: the service can broadcast the turn before send_chat returns.
        request_id = request_id or uuid.uuid4().hex
        self._pending[request_id] = channel
        while len(self._pending) > REMEMBERED_REQUESTS:
            self._pending.popitem(last=False)
        if message is not None:
            self._track(request_id, message)
        self._start_typing(request_id, channel)
        sent = await self.service.send_chat(
            text, chat_id=chat_id or self.config.chat_for(channel.id), request_id=request_id, speaker=speaker,
            channel_id=channel.id, **extra
        )
        if sent is None:
            self._pending.pop(request_id, None)
            self._stop_typing(request_id)
        return sent is not None

    def _start_typing(self, request_id: str, channel: Any) -> None:
        self._done_events[request_id] = done = asyncio.Event()
        self._typing_tasks[request_id] = asyncio.create_task(self._typing_for(request_id, channel, done))

    async def _typing_for(self, request_id: str, channel: Any, done: asyncio.Event) -> None:
        """Show "typing…" until ``done`` (discord.py repeats it every 5 s). Never worth more than a log line."""
        try:
            async with channel.typing():
                try:
                    await asyncio.wait_for(done.wait(), TYPING_TIMEOUT_S)
                except asyncio.TimeoutError:  # the answer may still come, so nothing is said in the channel
                    log.warning("typing timed out for request_id=%s", request_id)
        except (discord.DiscordException, OSError, asyncio.TimeoutError) as exc:  # Forbidden: no Send Messages here
            log.debug("could not show typing (%s)", type(exc).__name__)
        finally:
            self._typing_tasks.pop(request_id, None)
            self._done_events.pop(request_id, None)

    def _stop_typing(self, request_id: str) -> None:
        done, task = self._done_events.pop(request_id, None), self._typing_tasks.pop(request_id, None)
        if done is not None:
            done.set()
        if task is not None:
            task.cancel()  # it may still be waiting for Discord to accept the first "typing…"

    def stop_all_typing(self) -> None:
        """The service is gone, and with it the answers to what was asked."""
        for request_id in list(self._typing_tasks):
            self._stop_typing(request_id)

    def listens_to(self, message: Any) -> bool:
        """Whether this is a person's message in a mapped channel or a roleplay thread."""
        if message.author.id == self.bot_user_id or message.author.bot or message.webhook_id:
            return False
        return self.roleplays.get(message.channel.id) is not None or self.config.chat_for(message.channel.id) is not None

    async def on_message(self, message: Any, *, said: str = "", attachments: list[Any] | None = None) -> None:
        """A message in Discord -> a chat turn.

        For features: ``said`` is added to what was typed, and ``attachments`` replaces those of the message.
        """
        if message.author.id == self.bot_user_id or message.author.bot or message.webhook_id:
            return
        roleplay = self.roleplays.get(message.channel.id)
        if roleplay is None and self.config.chat_for(message.channel.id) is None:
            log.debug("ignoring a message in channel %s: not in [discord] channels, and no roleplay thread",
                      message.channel.id)
            return
        if message.is_system():
            return
        if roleplay is not None:
            await self._unarchive(message.channel)
        image, notes = await read_attachments(message.attachments if attachments is None else attachments)
        typed = message.clean_content.strip()
        # A turn carries one image, and one the user attached is the one they mean. It is the owner's
        # screen, so a guest's phrase is just text.
        if image is None and self._asks_for_screen(message.author.id, typed):
            image = await take_screenshot()
            if image is None:
                notes.append(SCREENSHOT_FAILED_NOTE)
        text = "\n".join(part for part in (typed, said, *notes) if part)
        if not text and image is None:
            return  # a sticker, an embed, ...
        reply_to = await self._reply_to(message)
        speaker = self._speaker(message.author)
        chat_id = roleplay["chat_id"] if roleplay is not None else None  # None = the channel's own chat
        if not await self._send_turn(text, message.channel, speaker, message=message, chat_id=chat_id, image=image,
                                     reply_to=reply_to):
            await send(message.channel, SERVICE_DOWN)

    async def _unarchive(self, thread: Any) -> None:
        """Discord archives a quiet thread; it must be open before we answer in it."""
        if not getattr(thread, "archived", False):
            return
        try:
            await thread.edit(archived=False)
        except (discord.DiscordException, OSError, asyncio.TimeoutError) as exc:  # posting reopens it as well
            log.warning("could not unarchive a roleplay thread (%s)", type(exc).__name__)

    def _asks_for_screen(self, user_id: int, text: str) -> bool:
        """Whether the owner said one of the ``screen_trigger_phrases``. It is their screen: owner only."""
        if user_id != self.config.owner_user_id or not self.config.triggers_screenshot(text):
            return False
        if self.config.hosted:
            log.info("no screenshot for a trigger phrase: not available in hosted mode")
            return False
        return True

    async def _refuses_screen(self, user: Any, respond: Any) -> bool:
        """The screen is the owner's: tell anyone else so, and return True. A host has no screen at all."""
        if self.config.hosted:
            await respond(NOT_WHEN_HOSTED)
            return True
        if user.id == self.config.owner_user_id:
            return False
        await respond(SCREENSHOT_OWNER_ONLY if self.config.owner_user_id else SCREENSHOT_NO_OWNER)
        return True

    async def screenshot(self, user: Any, channel: Any, text: str | None, respond: Any) -> None:
        """``/screenshot``: a chat turn with a fresh capture of the owner's screen. Owner only."""
        if await self._refuses_screen(user, respond):
            return
        text = (text or "").strip() or SCREENSHOT_TEXT
        image = await take_screenshot()
        if image is None:
            await respond(SCREENSHOT_FAILED)
        elif await self._send_turn(text, channel, self._speaker(user), image=image):
            await respond(f"[screenshot] {text}")
        else:
            await respond(SERVICE_DOWN)

    async def watch_on(self, user: Any, channel: Any, respond: Any) -> None:
        """``/watch on``: from now on a screenshot turn in this channel every ``[watch] interval_s``. Owner only."""
        if await self._refuses_screen(user, respond):
            return
        await self.watch.start(channel.id, lambda: self._watch_tick(channel, self._speaker(user)))
        await respond(f"Watching every {self.watch.interval_s:g}s, max {self.watch.max_per_hour}/hour.")

    async def watch_off(self, user: Any, respond: Any) -> None:
        if await self._refuses_screen(user, respond):
            return
        await respond("Stopped watching." if await self.watch.stop() else "not watching")

    async def watch_status_text(self) -> str:
        return NOT_WHEN_HOSTED if self.config.hosted else self.watch.status_text()

    async def _watch_tick(self, channel: Any, speaker: dict[str, Any]) -> bool:
        image = await take_screenshot()
        if image is None:
            return False
        self._watch_request = uuid.uuid4().hex
        sent = await self._send_turn(SCREENSHOT_TEXT, channel, speaker, request_id=self._watch_request, image=image,
                                     source="watch")
        if not sent:
            log.warning("skipped a watch capture: the companion service is not reachable")
        return sent

    async def on_reaction(self, payload: Any) -> None:
        """Someone put an emoji on a message: if it is one of Neuro's, that is a chat turn."""
        if payload.user_id == self.bot_user_id or self.config.chat_for(payload.channel_id) is None:
            return
        if payload.member is not None and payload.member.bot:
            return
        channel = self._channel(payload.channel_id)
        try:
            message = await channel.fetch_message(payload.message_id)
        except Exception as exc:  # noqa: BLE001 - a reaction is never worth an error in the channel
            log.warning("could not fetch a message someone reacted to (%s)", type(exc).__name__)
            return
        if message.author.id != self.bot_user_id:
            return
        owner = self.config.owner_name
        if posted_for(message.content):
            return  # someone's own words, only posted by the bot
        is_owner = payload.user_id == self.config.owner_user_id
        name = owner if is_owner else payload.member.display_name if payload.member is not None else "someone"
        text = f'[{name} reacted {payload.emoji} to your message: "{message.content[:REACTION_QUOTE_CHARS]}"]'
        speaker = {"id": str(payload.user_id), "name": name, "is_owner": is_owner}
        if not await self._send_turn(text, channel, speaker, source="discord-reaction"):
            await send(channel, SERVICE_DOWN)

    def _track(self, request_id: str, message: Any) -> None:
        self._messages[request_id] = message
        while len(self._messages) > REMEMBERED_MESSAGES:
            self._messages.popitem(last=False)

    async def _react(self, event: dict[str, Any]) -> None:
        """Put the emoji Neuro picked on the user's message."""
        emoji = event.get("react")
        if not emoji:
            return
        message = self._messages.get(str(event.get("request_id")))
        if message is None:
            if not self._logged_no_message:
                self._logged_no_message = True
                log.info("no Discord message to react to for this turn (logged once)")
            return
        try:
            await message.add_reaction(emoji)
        except discord.HTTPException as exc:  # not an emoji Discord knows, or no permission
            log.warning("could not add a reaction (HTTP %s)", exc.status)
        except (OSError, asyncio.TimeoutError) as exc:
            log.warning("could not add a reaction (%s)", type(exc).__name__)

    async def _reply_to(self, message: Any) -> dict[str, Any] | None:
        """The message this one answers with Discord's Reply feature, or None if it is not a reply."""
        reference = message.reference
        if reference is None or reference.message_id is None:
            return None
        referenced = reference.resolved
        if referenced is None:
            try:
                referenced = await message.channel.fetch_message(reference.message_id)
            except Exception as exc:  # noqa: BLE001 - the message itself must still get through
                log.warning("could not fetch a replied-to message (%s)", type(exc).__name__)
        if referenced is None or isinstance(referenced, discord.DeletedReferencedMessage):
            author_name, is_from_bot, content = "unknown", False, "(could not fetch)"
        else:
            author_name, content = referenced.author.display_name, referenced.content
            is_from_bot = referenced.author.id == self.bot_user_id
            if is_from_bot and (said := posted_for(content)):
                is_from_bot, (author_name, content) = False, said
        return {
            "message_id": str(reference.message_id),
            "author_name": author_name,
            "is_from_bot": is_from_bot,
            "content": content[:REPLY_QUOTE_CHARS],
        }

    # ---------------------------------------------------- service -> Discord

    def _shows(self, event: dict[str, Any]) -> bool:
        if event.get("display") == "all":
            return True
        return event.get("input_source") == "terminal" and self.config.mirror_terminal

    def _target(self, event: dict[str, Any], source: Any) -> Any:
        """Where an event is posted: the channel that asked, else the channel its chat is mapped to."""
        origin = self._pending.get(str(event.get("request_id")))
        if origin is not None:
            return origin
        if source == "terminal":  # the terminal mirror stays in the main channel, whatever chat is open there
            return self.channel
        return self._channel(self.config.channel_for(event.get("chat_id")))

    async def on_event(self, event: dict[str, Any]) -> None:
        if self.channel is None:
            return
        kind = event.get("type")
        if kind in ("reply", "error"):
            self._stop_typing(str(event.get("request_id")))  # before posting: Discord shows a late one for 10 s
            for request_id in event.get("merged") or ():  # earlier messages that are answered by this one
                self._stop_typing(str(request_id))
                self._pending.pop(str(request_id), None)
        if kind in ("reply", "proactive"):
            target = self._target(event, event.get("input_source"))
            self._pending.pop(str(event.get("request_id")), None)
            reply = str(event.get("reply") or "")
            if reply and self._shows(event):
                await send(target, reply)
                await self._react(event)
            await self.report_voice(only_changes=True)
            if event.get("speak") and self.voice.is_connected() and not self.voice.muted:
                self._speech += 1
                task = asyncio.create_task(self._speak_reply(str(event.get("id")), self._speech))
                self._speech_tasks.add(task)
                task.add_done_callback(self._speech_tasks.discard)
        elif kind == "user_message":
            source = str(event.get("source") or "other")
            if source in ("discord", "discord-reaction", "discord-voice") or event.get("request_id") in self._pending:
                return  # already in the channel
            if source == "terminal" and not self.config.mirror_terminal:
                return
            prefix = terminal_prefix(self.config.owner_name) if source == "terminal" else f"[{source}] "
            posted: list[Any] = []
            await send(self._target(event, source), f"{prefix}{event.get('text') or ''}", posted)
            if posted and event.get("request_id"):
                self._track(str(event["request_id"]), posted[0])
        elif kind == "error" and event.get("request_id") in self._pending:
            code = str(event.get("error") or "error")
            channel = self._pending.pop(event["request_id"])
            if event["request_id"] == self._watch_request:  # nobody asked, so nobody waits for an answer
                log.warning("a watch capture got no answer (%s)", code)
                return
            await send(channel, ERROR_TEXT.get(code, f"That didn't work ({code})."))

    # ----------------------------------------------------------------- voice

    async def on_speech(self, user_id: int, name: str, text: str) -> None:
        """Someone who may talk to Neuro said something in the call: a chat turn, answered in the call."""
        if self.channel is None:
            return
        chat_id = self.config.voice_chat_id
        channel = self._channel(self.config.channel_for(chat_id))
        speaker = {"id": str(user_id), "name": name, "is_owner": user_id == self.config.owner_user_id}
        posted: list[Any] = []
        if self.config.log_voice_transcripts:
            await send(channel, voice_prefix(name) + text, posted)
        image = None
        if self._asks_for_screen(user_id, text):
            image = await take_screenshot()
            if image is None:
                text = f"{text}\n{SCREENSHOT_FAILED_NOTE}"
        if not await self._send_turn(text, channel, speaker, message=posted[0] if posted else None, chat_id=chat_id,
                                     image=image, source="discord-voice"):
            await send(channel, SERVICE_DOWN)

    async def _speak_reply(self, reply_id: str, number: int) -> None:
        try:
            audio = await self.service.get_audio(reply_id)
        except ServiceUnavailable as exc:
            log.error("no audio for a reply (%s)", exc)
            return
        if audio and number == self._speech and not self.voice.muted:
            await self.voice.play_bytes(audio)

    async def report_voice(self, *, only_changes: bool = False) -> None:
        """Tell the service whether we are in a call, so that it knows who should speak."""
        channel = self.voice.channel
        state = (channel is not None, self.voice.muted, channel.id if channel is not None else None)
        if only_changes and state == self._reported_voice:
            return
        if await self.service.send_voice_state(*state):
            self._reported_voice = state

    async def join_voice(self, channel: Any) -> str:
        if not self.config.voice_enabled:
            return "voice disabled"
        async with self.follow.lock:
            try:
                await self.voice.join(channel)
            except VoiceError as exc:
                return str(exc)
            self.follow.joined_by_hand(channel)
            await self.report_voice()
        return f"joined {channel.name}"

    async def leave_voice(self) -> str:
        self.follow.left_by_hand()
        async with self.follow.lock:
            await self.voice.leave()
            await self.report_voice()
        return "left voice"

    async def set_auto_voice(self, user: Any, on: bool, respond: Any) -> None:
        """``/autovoice on|off``, until the bot restarts. Owner only."""
        if user.id != self.config.owner_user_id:
            await respond("Only my owner can change auto voice.")
            return
        if on and not self.config.voice_enabled:
            await respond("voice disabled")
            return
        self.follow.enabled = on
        await respond(self.follow.status_text())
        await self.follow.reconcile()  # they may already be in a call

    async def toggle_voice_mute(self) -> str:
        muted = self.voice.toggle_mute()
        await self.report_voice()
        return "voice muted" if muted else "voice unmuted"

    async def voice_status_text(self) -> str:
        channel = self.voice.channel
        where = f"in {channel.name}" if channel is not None else "not in a call"
        where = f"{where} (muted)" if self.voice.muted else where
        return f"{where}; {self.follow.status_text()}" if self.config.owner_user_id else where

    # -------------------------------------------------------------- commands

    async def _find_chat(self, wanted: str) -> dict[str, Any] | None:
        """A chat by id, or by title (newest first, case ignored)."""
        chats = await self.service.get_json("/history/list") or []
        wanted = wanted.strip()
        for chat in chats:
            if chat["chat_id"] == wanted:
                return chat
        return next((chat for chat in chats if chat["title"].lower() == wanted.lower()), None)

    async def chats_text(self) -> str:
        chats = await self.service.get_json("/history/list") or []
        if not chats:
            return "No chats yet."
        lines = [f"`{c['chat_id']}` {c['title']} ({c['message_count']} messages)" for c in chats[:CHATS_SHOWN]]
        return "\n".join(lines)

    async def status_text(self) -> str:
        status = await self.service.get_json("/status") or {}
        mood = status.get("mood") or {}
        return (
            f"Requests today: {status.get('ok_count', '?')} / {status.get('daily_limit', '?')}\n"
            f"Model: {status.get('model') or 'unknown'}\n"
            f"Mood: energy {float(mood.get('energy', 0)):.2f}, mischief {float(mood.get('mischief', 0)):.2f}"
        )

    async def import_chat(self, wanted: str, user_name: str, channel: Any, respond: Any) -> None:
        """Replay a chat into a new public thread of ``channel``. ``respond(text)`` answers the command."""
        chat = await self._find_chat(wanted)
        messages = await self.service.get_json(f"/history/{quote(chat['chat_id'])}/messages") if chat else None
        if messages is None:
            await respond("No chat with that id. `/chats` lists them.")
            return
        if not messages:
            await respond("That chat has no messages.")
            return
        name = (chat["title"] or chat["chat_id"])[:THREAD_NAME_LIMIT]
        try:
            thread = await channel.create_thread(name=name, type=discord.ChannelType.public_thread)
        except discord.HTTPException as exc:
            log.error("could not create a thread (HTTP %s)", exc.status)
            await respond(NO_THREAD)
            return
        # Answer now: a long replay is rate limited and can outlast the interaction (15 minutes).
        await respond(f"Importing {len(messages)} messages into {thread.mention}.")
        for done, message in enumerate(messages):
            text = message["content"]
            if message["role"] == "user":
                text = f"**{user_name}:** {text}"
            if not await send(thread, text):
                await send(thread, f"Import stopped after {done} of {len(messages)} messages.")
                return
        await send(thread, f"*{IMPORT_FOOTER}*")

    # -------------------------------------------------------------- roleplay

    async def rp_start(self, user: Any, channel: Any, scenario: str, title: str | None, respond: Any) -> None:
        """``/rp start``: a new thread of ``channel`` with a roleplay chat of its own. Owner only."""
        if user.id != self.config.owner_user_id:
            await respond("Only my owner can start roleplay.")
            return
        if is_thread(channel):
            await respond("You can't start roleplay from inside a thread — use the main channel.")
            return
        if not hasattr(channel, "create_thread"):  # the text chat of a voice channel
            await respond("This channel can't have threads. Use a text channel.")
            return
        scenario = scenario.strip()
        if not 0 < len(scenario) <= SCENARIO_MAX_CHARS:
            await respond(RP_SCENARIO_SIZE)
            return
        chat = await self.service.post_json("/rp/start", {"scenario": scenario, "title": title or ""})
        if chat is None:  # a service from before /rp
            raise ServiceUnavailable("no /rp/start")
        title = chat["title"]
        try:
            thread = await channel.create_thread(
                name=title, type=discord.ChannelType.public_thread, auto_archive_duration=RP_ARCHIVE_MINUTES
            )
        except discord.HTTPException as exc:
            log.error("could not create a thread (HTTP %s)", exc.status)
            await respond(NO_THREAD)
            return
        self.roleplays.add(
            thread.id, chat_id=chat["chat_id"], title=title, scenario_preview=one_line(scenario, SCENARIO_PREVIEW_CHARS)
        )
        await send(thread, f"**{title}**\n_{scenario}_\n\nSet the scene — or I can open it for you.")
        await respond(f"Roleplay started → {thread.mention}")

    async def rp_status(self, channel: Any, respond: Any) -> None:
        roleplay = self.roleplays.get(channel.id)
        if roleplay is not None:
            await respond(f"Roleplay: {roleplay['title']} (chat {roleplay['chat_id']})")
        else:
            await respond("This thread isn't a roleplay." if is_thread(channel) else "Not in roleplay.")

    async def rp_list_text(self) -> str:
        lines = [f"<#{thread_id}> — {rp['title']} (chat {rp['chat_id']})" for thread_id, rp in self.roleplays.newest_first()]
        while len("\n".join(lines)) > MESSAGE_LIMIT:
            lines.pop()  # the oldest ones that do not fit
        return "\n".join(lines) or "No roleplays yet."

    async def _owned_roleplay(self, user: Any, channel: Any, respond: Any) -> Entry | None:
        """The roleplay of this thread, or None (and the user is told why) if there is none or it is not theirs to change."""
        if user.id != self.config.owner_user_id:
            await respond("Only my owner can change a roleplay.")
            return None
        roleplay = self.roleplays.get(channel.id)
        if roleplay is None:
            await respond(RP_NOT_A_THREAD)
        return roleplay

    async def rp_rename(self, user: Any, channel: Any, new_title: str, respond: Any) -> None:
        """``/rp rename``: the chat, the registry and the thread. The chat goes first: if the service is down, nothing changes."""
        roleplay = await self._owned_roleplay(user, channel, respond)
        if roleplay is None:
            return
        title = one_line(new_title, ROLEPLAY_TITLE_MAX_CHARS)
        if not title:
            await respond("A title can't be empty.")
            return
        if await self.service.post_json("/rp/rename", {"chat_id": roleplay["chat_id"], "new_title": title}) is None:
            await respond("The chat of this roleplay is gone.")
            return
        self.roleplays.rename(channel.id, title)
        try:
            await channel.edit(name=title)
        except discord.HTTPException as exc:
            log.error("could not rename a thread (HTTP %s)", exc.status)
            await respond("Renamed the chat, but Discord refused to rename the thread.")
            return
        await respond("Renamed.")

    async def rp_end(self, user: Any, channel: Any, respond: Any) -> None:
        """``/rp end``: forget the thread and archive it. The chat stays in history."""
        roleplay = await self._owned_roleplay(user, channel, respond)
        if roleplay is None:
            return
        self.roleplays.remove(channel.id)
        await respond(f"Roleplay ended. History kept as chat {roleplay['chat_id']}.")  # first: a post reopens a thread
        try:
            await channel.edit(archived=True)
        except discord.HTTPException as exc:
            log.error("could not archive a thread (HTTP %s)", exc.status)


class NeuroBot(discord.Client):
    def __init__(self, config: DiscordConfig, service: ServiceClient, registry: ThreadRegistry | None = None) -> None:
        intents = discord.Intents.default()  # includes voice_states, which auto voice needs
        intents.message_content = True
        # The model's text must never ping anyone.
        super().__init__(
            intents=intents, allowed_mentions=discord.AllowedMentions.none(), max_messages=CACHED_MESSAGES
        )
        self.config = config
        self.service = service
        self.bridge = Bridge(config, service, registry)
        self.bridge.follow.find_owner = self._owner_channel
        self.command_log = CommandLog(config, service, self.bridge.roleplays)
        self.exit_code = 0
        self._started = False
        self._service_task: asyncio.Task[None] | None = None
        self._sync_task: asyncio.Task[None] | None = None
        self._loops: list[Callable[[], Awaitable[None]]] = []  # of the features
        self._loop_tasks: list[asyncio.Task[None]] = []
        self._message_listeners: list[Callable[[Any], Awaitable[Any]]] = []  # of the features
        self.tree = app_commands.CommandTree(self)
        self.tree.error(self._on_command_error)
        self._add_commands()

    def add_loop(self, run: Callable[[], Awaitable[None]]) -> None:
        """Run this while the bot is connected (for ``discord_bot/features``). Call it before the bot starts."""
        self._loops.append(run)

    def add_listener(self, listener: Callable[[Any], Awaitable[Any]], name: str = "on_message") -> None:
        """Let a feature see every message before the bridge does. One that returns True has dealt with the message.

        ``discord.Client`` has no ``add_listener``; this one is ours, and only knows ``on_message``.
        """
        if name != "on_message":
            raise ValueError(f"no listeners for {name}")
        self._message_listeners.append(listener)

    @staticmethod
    async def _run_loop(run: Callable[[], Awaitable[None]]) -> None:
        try:
            await run()
        except Exception as exc:  # noqa: BLE001 - a feature must not take the bot down, nor end unnoticed
            log.error("a feature loop has ended (%s)", type(exc).__name__)

    def _add_commands(self) -> None:
        @self.tree.command(name="import", description="Replay a chat from history into a new thread")
        @app_commands.describe(chat_id="Chat id from /chats, or a chat title")
        async def import_(interaction: discord.Interaction, chat_id: str) -> None:
            await self._answer(
                interaction,
                lambda respond: self.bridge.import_chat(
                    chat_id, interaction.user.display_name, interaction.channel, respond
                ),
            )

        @self.tree.command(name="screenshot", description="Show me your screen (owner only)")
        @app_commands.describe(text="What to say about it")
        async def screenshot(interaction: discord.Interaction, text: str | None = None) -> None:
            await self._answer(
                interaction,
                lambda respond: self.bridge.screenshot(interaction.user, interaction.channel, text, respond),
            )

        watch = app_commands.Group(name="watch", description="Let me look at your screen now and then")

        @watch.command(name="on", description="Start looking at your screen now and then (owner only)")
        async def watch_on(interaction: discord.Interaction) -> None:
            await self._answer(
                interaction, lambda respond: self.bridge.watch_on(interaction.user, interaction.channel, respond)
            )

        @watch.command(name="off", description="Stop looking at your screen (owner only)")
        async def watch_off(interaction: discord.Interaction) -> None:
            await self._answer(interaction, lambda respond: self.bridge.watch_off(interaction.user, respond))

        @watch.command(name="status", description="Whether I'm watching your screen")
        async def watch_status(interaction: discord.Interaction) -> None:
            await self._answer(interaction, self._text_reply(self.bridge.watch_status_text))

        self.tree.add_command(watch)

        rp = app_commands.Group(name="rp", description="Roleplay, each one in a thread of its own")

        # ``anywhere``: these are used in roleplay threads, which are not mapped channels, and show nothing but
        # that thread's own roleplay. Not so ``list``.
        @rp.command(name="start", description="Start a roleplay in a new thread (owner only)")
        @app_commands.describe(scenario="Who, where and when", title="Name of the thread; I make one up if you leave it out")
        async def rp_start(interaction: discord.Interaction, scenario: str, title: str | None = None) -> None:
            await self._answer(
                interaction,
                lambda respond: self.bridge.rp_start(interaction.user, interaction.channel, scenario, title, respond),
                anywhere=True,
            )

        @rp.command(name="status", description="Which roleplay this thread is")
        async def rp_status(interaction: discord.Interaction) -> None:
            await self._answer(
                interaction, lambda respond: self.bridge.rp_status(interaction.channel, respond), anywhere=True
            )

        @rp.command(name="list", description="List the running roleplays")
        async def rp_list(interaction: discord.Interaction) -> None:
            await self._answer(interaction, self._text_reply(self.bridge.rp_list_text))

        @rp.command(name="rename", description="Rename this roleplay (owner only)")
        @app_commands.describe(new_title="The new name of the thread and the chat")
        async def rp_rename(interaction: discord.Interaction, new_title: str) -> None:
            await self._answer(
                interaction,
                lambda respond: self.bridge.rp_rename(interaction.user, interaction.channel, new_title, respond),
                anywhere=True,
            )

        @rp.command(name="end", description="End this roleplay and archive the thread (owner only)")
        async def rp_end(interaction: discord.Interaction) -> None:
            await self._answer(
                interaction, lambda respond: self.bridge.rp_end(interaction.user, interaction.channel, respond),
                anywhere=True,
            )

        self.tree.add_command(rp)

        @self.tree.command(name="chats", description="List recent chats")
        async def chats(interaction: discord.Interaction) -> None:
            await self._answer(interaction, self._text_reply(self.bridge.chats_text))

        @self.tree.command(name="status", description="Requests today, model and mood")
        async def status(interaction: discord.Interaction) -> None:
            await self._answer(interaction, self._text_reply(self.bridge.status_text))

        @self.tree.command(name="join", description="Join a voice channel and speak replies there")
        @app_commands.describe(channel="The voice channel to join")
        async def join(interaction: discord.Interaction, channel: discord.VoiceChannel) -> None:
            await self._answer(interaction, self._text_reply(lambda: self.bridge.join_voice(channel)))

        @self.tree.command(name="leave", description="Leave the voice channel")
        async def leave(interaction: discord.Interaction) -> None:
            await self._answer(interaction, self._text_reply(self.bridge.leave_voice))

        @self.tree.command(name="vmute", description="Mute or unmute my voice in the call")
        async def vmute(interaction: discord.Interaction) -> None:
            await self._answer(interaction, self._text_reply(self.bridge.toggle_voice_mute))

        @self.tree.command(name="vcstatus", description="Which voice channel I'm in")
        async def vcstatus(interaction: discord.Interaction) -> None:
            await self._answer(interaction, self._text_reply(self.bridge.voice_status_text))

        autovoice = app_commands.Group(name="autovoice", description="Whether I follow my owner in and out of voice")

        @autovoice.command(name="on", description="Join, change and leave voice channels with you (owner only)")
        async def autovoice_on(interaction: discord.Interaction) -> None:
            await self._answer(
                interaction, lambda respond: self.bridge.set_auto_voice(interaction.user, True, respond)
            )

        @autovoice.command(name="off", description="Stop following you in and out of voice (owner only)")
        async def autovoice_off(interaction: discord.Interaction) -> None:
            await self._answer(
                interaction, lambda respond: self.bridge.set_auto_voice(interaction.user, False, respond)
            )

        self.tree.add_command(autovoice)

    @staticmethod
    def _text_reply(build: Any) -> Any:
        async def run(respond: Any) -> None:
            await respond(await build())

        return run

    async def _answer(self, interaction: discord.Interaction, run: Any, *, anywhere: bool = False) -> None:
        # History is private: only people who can read a mapped channel may ask for it.
        if not anywhere and self.config.chat_for(interaction.channel_id) is None:
            await interaction.response.send_message("Use this in the companion channel.", ephemeral=True)
            return
        await interaction.response.defer(thinking=True)

        async def respond(text: str, **extra: Any) -> None:  # ``file=discord.File(...)``
            await interaction.followup.send(text[:MESSAGE_LIMIT], **extra)
            interaction.extras[REPLY_KEY] = text  # for the command log

        try:
            await run(respond)
        except ServiceUnavailable as exc:
            log.error("a command could not reach the companion service (%s)", exc)
            await respond(SERVICE_DOWN)

    async def on_app_command_completion(self, interaction: discord.Interaction, command: Any) -> None:
        """discord.py calls this after every command that did not fail, subcommands included."""
        await self.command_log.completed(interaction, command)

    async def _on_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        name = type(getattr(error, "original", error)).__name__
        log.error("a command failed (%s)", name, exc_info=error)
        if interaction.command is None:  # one that Discord still lists, but we no longer have
            return
        text = f"That didn't work ({name})."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(text)
            else:
                await interaction.response.send_message(text, ephemeral=True)
        except (discord.DiscordException, OSError) as exc:
            log.warning("could not say that a command failed (%s)", type(exc).__name__)
        await self.command_log.failed(interaction, interaction.command, name)

    async def setup_hook(self) -> None:
        # In the background: Discord allows this only about twice a minute, and discord.py waits that out,
        # so a bot that is closed and opened again soon after would take a minute to come online.
        self._sync_task = asyncio.create_task(self._sync_commands())

    async def _sync_commands(self) -> None:
        guild = discord.Object(id=self.config.guild_id)
        self.tree.copy_global_to(guild=guild)
        try:
            await self.tree.sync(guild=guild)
        except discord.HTTPException as exc:
            log.error("slash commands not registered (HTTP %s): check guild_id and the "
                      "applications.commands scope", exc.status)

    async def _fail(self, message: str) -> None:
        log.error("%s", message)
        self.exit_code = 1
        await self.close()

    async def on_ready(self) -> None:
        if self._started:
            return  # discord.py fires this again after a gateway reconnect
        self._started = True
        try:
            channel = await self.fetch_channel(self.config.chat_channel_id)
        except discord.DiscordException as exc:
            await self._fail(f"cannot open chat_channel_id ({type(exc).__name__}): check the id and my permissions")
            return
        try:
            await self.service.connect()
        except ServiceUnavailable:
            await self._fail("companion service not reachable: start `python -m core.companion_service` first")
            return
        self.bridge.channels = await self._other_channels()
        self.bridge.channel = channel
        self.bridge.bot_user_id = self.user.id if self.user else None
        self._service_task = asyncio.create_task(
            self.service.run(self.bridge.on_event, self.bridge.report_voice, self.bridge.stop_all_typing)
        )
        self.bridge.follow.start()
        self._loop_tasks = [asyncio.create_task(self._run_loop(run)) for run in self._loops]
        log.info("bridging the companion service and #%s, plus %d more channel(s)", channel, len(self.bridge.channels))

    async def _other_channels(self) -> dict[int, Any]:
        """The mapped channels besides the main one; one that cannot be opened is logged and left out."""
        found: dict[int, Any] = {}
        for channel_id in map(int, self.config.channels):
            if channel_id == self.config.chat_channel_id:
                continue
            try:
                found[channel_id] = await self.fetch_channel(channel_id)
            except discord.DiscordException as exc:
                log.error("cannot open channel %s from [discord] channels (%s): check the id and my permissions",
                          channel_id, type(exc).__name__)
        return found

    async def on_message(self, message: discord.Message) -> None:
        if self.bridge.channel is None:
            return
        for listener in self._message_listeners:
            try:
                if await listener(message):
                    return
            except Exception as exc:  # noqa: BLE001 - a feature must not cost the user the answer
                log.error("a message listener failed (%s)", type(exc).__name__)
        await self.bridge.on_message(message)

    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        if self.bridge.channel is not None:
            await self.bridge.on_reaction(payload)

    async def on_voice_state_update(self, member: Any, before: Any, after: Any) -> None:
        """Someone may move the bot or throw it out of the call: the service must hear about it."""
        if member.id == self.bridge.bot_user_id and before.channel != after.channel:
            await asyncio.sleep(VOICE_SETTLE_S)
            await self.bridge.report_voice(only_changes=True)
            return
        if self.bridge.channel is None or member.id != self.config.owner_user_id or before.channel == after.channel:
            return  # before.channel == after.channel: only muted, deafened, streaming, ...
        if self._follows_in((after.channel or before.channel).guild):
            await self.bridge.follow.owner_moved(before.channel, after.channel)

    def _follows_in(self, guild: Any) -> bool:
        return self.config.guild_id in (0, guild.id)

    def _owner_channel(self) -> Any | None:
        """The voice channel the owner is in now, or None. Members in voice are cached without the members intent."""
        for guild in filter(self._follows_in, self.guilds):
            member = guild.get_member(self.config.owner_user_id)
            if member is not None and member.voice is not None and member.voice.channel is not None:
                return member.voice.channel
        return None

    async def close(self) -> None:
        await self.bridge.follow.stop()
        await self.bridge.watch.stop()
        for task in (self._sync_task, self._service_task, *self._loop_tasks):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        if self.bridge.voice.voice_client is not None:
            await self.bridge.leave_voice()  # before the socket closes
        await self.service.close()
        self.bridge.stop_all_typing()
        await super().close()


async def run(config_path: str = str(DEFAULT_CONFIG_PATH)) -> int:
    """Run until closed; returns the process exit code."""
    config = load_discord_config(config_path)
    if not config.enabled:
        log.info("disabled ([discord] enabled = false)")
        return 0
    try:
        config.validate()
        token = resolve_token()
    except BotConfigError as exc:
        log.error("%s", exc)
        return 1
    if not config.owner_user_id:
        log.warning("owner_user_id is not set under [discord]: everyone is a guest, and screenshots are off")
    if config.hosted and config.voice_enabled and shutil.which("ffmpeg") is None:
        log.warning("ffmpeg not found: voice send will join silently — install ffmpeg (see deploy/hosted.md)")
    app_config = load_config(config_path)
    bot = NeuroBot(config, ServiceClient(app_config), ThreadRegistry(REGISTRY_PATH))
    setup_features(bot, lambda: app_config)
    try:
        async with bot:
            await bot.start(token)
    except discord.LoginFailure:
        log.error("Discord rejected the bot token: reset it in the Developer Portal and store the new one")
        return 1
    except discord.PrivilegedIntentsRequired:
        log.error("turn on Message Content Intent for this bot in the Developer Portal")
        return 1
    return bot.exit_code


def main() -> int:
    discord.utils.setup_logging()
    stop_on_ctrl_break()
    claim = claim_single_instance(INSTANCE_NAME)  # held until the process ends
    if claim is None:
        log.info("the bot is already running, nothing to do")
        return 0
    try:
        with pid_file(Path(load_config().paths.memory_dir) / BOT_LOCK_NAME):  # how the tray sees that we run
            return asyncio.run(run())
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
