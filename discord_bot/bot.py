"""Discord bot for the companion. Run: ``discord_bot\\.venv\\Scripts\\python -m discord_bot.bot``.

The bot has no brain of its own. It forwards messages from one channel to the companion
service and posts what the service broadcasts. ``Bridge`` holds that logic without touching the
gateway, so tests drive it with fakes; ``NeuroBot`` wires it to discord.py.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
import logging
import sys
from typing import Any
from urllib.parse import quote
import uuid

import discord
from discord import app_commands

from core.config import DEFAULT_CONFIG_PATH, load_config
from discord_bot.config import BotConfigError, DiscordConfig, load_discord_config, resolve_token
from discord_bot.service_client import ServiceClient, ServiceUnavailable
from discord_bot.voice import VoiceController, VoiceError

log = logging.getLogger("discord_bot")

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
IMPORT_FOOTER = "imported from terminal history"
SERVICE_DOWN = "The companion service isn't reachable right now. Try again in a moment."
ERROR_TEXT = {
    "busy": "Still answering the last message. Try again in a moment.",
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


class Bridge:
    """Routes between one Discord channel and the companion service."""

    def __init__(self, config: DiscordConfig, service: Any) -> None:
        self.config = config
        self.service = service
        self.channel: Any | None = None  # set once the bot is ready
        self.bot_user_id: int | None = None
        self._sent: deque[str] = deque(maxlen=REMEMBERED_REQUESTS)  # request ids of our own turns
        self._messages: OrderedDict[str, Any] = OrderedDict()  # request id -> the user's message in Discord
        self._logged_no_message = False
        self.voice = VoiceController()
        self._reported_voice: tuple[bool, bool, int | None] = (False, False, None)  # what the service knows
        self._speech = 0  # counts spoken replies, so that a slow older one cannot cut off a newer one
        self._speech_tasks: set[asyncio.Task[None]] = set()

    # ---------------------------------------------------- Discord -> service

    async def on_message(self, message: Any) -> None:
        if message.author.id == self.bot_user_id or message.author.bot or message.webhook_id:
            return
        if message.channel.id != self.config.chat_channel_id or message.is_system():
            return
        image, notes = await read_attachments(message.attachments)
        text = "\n".join(part for part in (message.clean_content.strip(), *notes) if part)
        if not text and image is None:
            return  # a sticker, an embed, ...
        reply_to = await self._reply_to(message)
        # Remembered before sending: the service can broadcast the turn before send_chat returns.
        request_id = uuid.uuid4().hex
        self._sent.append(request_id)
        self._track(request_id, message)
        sent = await self.service.send_chat(
            text, chat_id=self.config.active_chat_id, image=image, request_id=request_id, reply_to=reply_to
        )
        if sent is None:
            await send(message.channel, SERVICE_DOWN)

    async def on_reaction(self, payload: Any) -> None:
        """Someone put an emoji on a message: if it is one of Neuro's, that is a chat turn."""
        if payload.user_id == self.bot_user_id or payload.channel_id != self.config.chat_channel_id:
            return
        if payload.member is not None and payload.member.bot:
            return
        try:
            message = await self.channel.fetch_message(payload.message_id)
        except Exception as exc:  # noqa: BLE001 - a reaction is never worth an error in the channel
            log.warning("could not fetch a message someone reacted to (%s)", type(exc).__name__)
            return
        if message.author.id != self.bot_user_id:
            return
        owner = self.config.owner_name
        if message.content.startswith(terminal_prefix(owner)):
            return  # the owner's own words, only posted by the bot
        request_id = uuid.uuid4().hex
        self._sent.append(request_id)
        quote_text = message.content[:REACTION_QUOTE_CHARS]
        sent = await self.service.send_chat(
            f'[{owner} reacted {payload.emoji} to your message: "{quote_text}"]',
            chat_id=self.config.active_chat_id, request_id=request_id, source="discord-reaction",
        )
        if sent is None:
            await send(self.channel, SERVICE_DOWN)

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
            prefix = terminal_prefix(self.config.owner_name)
            if is_from_bot and content.startswith(prefix):  # the owner's words, posted by the bot
                author_name, is_from_bot, content = self.config.owner_name, False, content[len(prefix):]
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

    async def on_event(self, event: dict[str, Any]) -> None:
        if self.channel is None:
            return
        kind = event.get("type")
        if kind in ("reply", "proactive"):
            reply = str(event.get("reply") or "")
            if reply and self._shows(event):
                await send(self.channel, reply)
                await self._react(event)
            await self.report_voice(only_changes=True)
            if "discord" in (event.get("speak_to") or []) and self.voice.is_connected() and not self.voice.muted:
                self._speech += 1
                task = asyncio.create_task(self._speak_reply(str(event.get("id")), self._speech))
                self._speech_tasks.add(task)
                task.add_done_callback(self._speech_tasks.discard)
        elif kind == "user_message":
            source = str(event.get("source") or "other")
            if source in ("discord", "discord-reaction") or event.get("request_id") in self._sent:
                return  # already in the channel
            if source == "terminal" and not self.config.mirror_terminal:
                return
            prefix = terminal_prefix(self.config.owner_name) if source == "terminal" else f"[{source}] "
            posted: list[Any] = []
            await send(self.channel, f"{prefix}{event.get('text') or ''}", posted)
            if posted and event.get("request_id"):
                self._track(str(event["request_id"]), posted[0])
        elif kind == "error" and event.get("request_id") in self._sent:
            code = str(event.get("error") or "error")
            await send(self.channel, ERROR_TEXT.get(code, f"That didn't work ({code})."))

    # ----------------------------------------------------------------- voice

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
        try:
            await self.voice.join(channel)
        except VoiceError as exc:
            return str(exc)
        await self.report_voice()
        return f"joined {channel.name}"

    async def leave_voice(self) -> str:
        await self.voice.leave()
        await self.report_voice()
        return "left voice"

    async def toggle_voice_mute(self) -> str:
        muted = self.voice.toggle_mute()
        await self.report_voice()
        return "voice muted" if muted else "voice unmuted"

    async def voice_status_text(self) -> str:
        channel = self.voice.channel
        where = f"in {channel.name}" if channel is not None else "not in a call"
        return f"{where} (muted)" if self.voice.muted else where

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

    async def import_chat(self, wanted: str, user_name: str, respond: Any) -> None:
        """Replay a chat into a new public thread. ``respond(text)`` answers the command."""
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
            thread = await self.channel.create_thread(name=name, type=discord.ChannelType.public_thread)
        except discord.HTTPException as exc:
            log.error("could not create a thread (HTTP %s)", exc.status)
            await respond("I couldn't create a thread here. Check my Create Public Threads permission.")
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


class NeuroBot(discord.Client):
    def __init__(self, config: DiscordConfig, service: ServiceClient) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        # The model's text must never ping anyone.
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        self.config = config
        self.service = service
        self.bridge = Bridge(config, service)
        self.exit_code = 0
        self._started = False
        self._service_task: asyncio.Task[None] | None = None
        self.tree = app_commands.CommandTree(self)
        self._add_commands()

    def _add_commands(self) -> None:
        @self.tree.command(name="import", description="Replay a chat from history into a new thread")
        @app_commands.describe(chat_id="Chat id from /chats, or a chat title")
        async def import_(interaction: discord.Interaction, chat_id: str) -> None:
            await self._answer(
                interaction,
                lambda respond: self.bridge.import_chat(chat_id, interaction.user.display_name, respond),
            )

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

    @staticmethod
    def _text_reply(build: Any) -> Any:
        async def run(respond: Any) -> None:
            await respond(await build())

        return run

    async def _answer(self, interaction: discord.Interaction, run: Any) -> None:
        # History is private: only people who can read the chat channel may ask for it.
        if interaction.channel_id != self.config.chat_channel_id:
            await interaction.response.send_message("Use this in the companion channel.", ephemeral=True)
            return
        await interaction.response.defer(thinking=True)

        async def respond(text: str) -> None:
            await interaction.followup.send(text[:MESSAGE_LIMIT])

        try:
            await run(respond)
        except ServiceUnavailable as exc:
            log.error("a command could not reach the companion service (%s)", exc)
            await respond(SERVICE_DOWN)

    async def setup_hook(self) -> None:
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
        self.bridge.channel = channel
        self.bridge.bot_user_id = self.user.id if self.user else None
        self._service_task = asyncio.create_task(self.service.run(self.bridge.on_event, self.bridge.report_voice))
        log.info("bridging the companion service and #%s", channel)

    async def on_message(self, message: discord.Message) -> None:
        if self.bridge.channel is not None:
            await self.bridge.on_message(message)

    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        if self.bridge.channel is not None:
            await self.bridge.on_reaction(payload)

    async def on_voice_state_update(self, member: Any, before: Any, after: Any) -> None:
        """Someone may move the bot or throw it out of the call: the service must hear about it."""
        if member.id == self.bridge.bot_user_id and before.channel != after.channel:
            await asyncio.sleep(VOICE_SETTLE_S)
            await self.bridge.report_voice(only_changes=True)

    async def close(self) -> None:
        if self._service_task is not None:
            self._service_task.cancel()
            await asyncio.gather(self._service_task, return_exceptions=True)
        if self.bridge.voice.voice_client is not None:
            await self.bridge.leave_voice()  # before the socket closes
        await self.service.close()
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
    bot = NeuroBot(config, ServiceClient(load_config(config_path)))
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
    try:
        return asyncio.run(run())
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
