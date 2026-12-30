"""``Bridge``: routes between the mapped Discord channels and the companion service.

It never touches the gateway, so tests drive it with fakes. The turns with a screenshot, ``/rp`` and the history commands
are base classes in ``bridge_screen``, ``bridge_roleplay`` and ``bridge_history``; the turns themselves, what the service
sends back, and voice are here.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import logging
import time
from typing import Any
from urllib.parse import quote
import uuid

import discord

from core.history import parse_ts
from core.personality import PERSONALITIES
from discord_bot.bridge_history import HistoryViews
from discord_bot.bridge_roleplay import RoleplayThreads
from discord_bot.bridge_screen import SCREENSHOT_FAILED_NOTE, ScreenTurns, take_screenshot
from discord_bot.config import DiscordConfig
from discord_bot.handled import Handled
from discord_bot.messages import (
    NETWORK_ERRORS, SEND_TIMEOUT_S, SERVICE_DOWN, described, posted_for, read_attachments, send, terminal_prefix, voice_prefix,
)
from discord_bot.rp import ThreadRegistry
from discord_bot.service_client import ServiceUnavailable
from discord_bot.voice import VoiceController, VoiceError
from discord_bot.voice_follow import VoiceFollow
from discord_bot.voice_receive import VoiceReceiver
from discord_bot.watch import ScreenWatch

log = logging.getLogger("discord_bot")

REMEMBERED_REQUESTS = 200
REMEMBERED_MESSAGES = 20  # user messages the bot can still react to
REACTION_QUOTE_CHARS = 200  # how much of a reacted-to message is sent along
REPLY_QUOTE_CHARS = 300  # how much of a replied-to message is sent along
# "typing…" ends by then, also if the answer never comes. The service gives up on a turn after 120 s, and its answer must come
# first, also for a message behind the five turns that can wait and the one that runs: this is only for a service that hangs.
TYPING_TIMEOUT_S = 780.0
SERVICE_LOST_S = 30.0  # how long a service that went away may take to come back before the user hears of it
LAST_WORDS_S = 3.0  # how long the bot, when it closes, waits for what was just said in the call
UNREAD_S = 24 * 3600.0  # how long a message that got no answer waits for the service, or the next one of the same person
LATE_START = "[written "  # the remark before such a message begins with this
OLD_PICTURE = "[the picture is from then, not from now]"
LATE_AFTER = timedelta(minutes=10)  # a missed message that is older says so
ERROR_TEXT = {
    "busy": "Still answering the last messages. Try again in a moment.",
    "timeout": "That took me too long, so I stopped. Try again.",
    "BrainValidationError": "I lost my train of thought there. Say it again?",
    "GeminiRateLimitError": "Rate limited by Gemini. Try again in a bit.",
    "GeminiBlockedError": "Gemini's filters stopped that one. Try putting it another way.",
    "GeminiError": "Gemini isn't answering right now. Try again in a moment.",
    "PromptBudgetExceeded": "That is too much text for me at once. Try a shorter message.",
    "unknown_chat": "This roleplay is gone: its chat was deleted, or is not in the restored backup. Start a new one with /rp start.",
    "MissingAPIKeyError": "No Gemini key is set up yet.",
}
UNHEARD = ("busy", "timeout")  # errors before or without the brain, which keeps what it could not answer by itself
# Nobody keeps these: the next message would fail too. The last three are a picture that the service refused before the brain saw it.
HOPELESS = ("GeminiBlockedError", "PromptBudgetExceeded", "unknown_chat", "unsupported_image_mime", "invalid_image", "image_too_large")
IMAGE_ONLY = "[image]"  # what the chat has for a picture without a word (``IMAGE_MARK`` in core/brain.py)
VOICE_NOTE = "[voice note] "  # what features/voice_notes.py puts before what is said in one
NO_ANSWER = "I still have no answer to that. Something is stuck, so try again."
KEPT = " I kept what you wrote: I'll read it once I can, or together with your next message."
# For what only this bot has, and no bot that starts after it finds again: in a roleplay thread, or from a guest.
KEPT_FOR_NOW = " I kept what you wrote for now: I'll read it once I can, or together with your next message, but a restart loses it."


@dataclass(slots=True)
class Turn:
    """What was asked, kept until it is answered: after a lost connection the service gets it again."""

    text: str
    channel: Any
    speaker: dict[str, Any]
    extra: dict[str, Any]  # the other arguments of ``ServiceClient.send_chat``
    typed: bool = False  # a message in Discord, not a command, something said or a timer
    again: bool = False  # it was sent a second time
    own: str | None = None  # the part of ``text`` in the user's own words; None: all of it
    at: datetime | None = None  # when it was written, by Discord's clock
    ids: tuple[int, ...] = ()  # the messages in Discord that it is made of


def _is_after(raw: str, moment: datetime) -> bool:
    """Whether a time of the chat history is not before ``moment``, which is by Discord's clock."""
    at = parse_ts(raw)
    return at is not None and at >= moment - timedelta(minutes=1)


def _late_remark(at: datetime, now: datetime) -> list[str]:
    """A line that says when something was written, unless that was just now."""
    if now - at <= LATE_AFTER:
        return []
    minutes = round((now - at).total_seconds() / 60)
    ago = f"{minutes} minutes" if minutes < 90 else f"{round(minutes / 60)} hours"
    return [f"{LATE_START}{ago} ago, while you were offline]"]


def _lines(parts: Iterable[str]) -> str:
    return "\n".join(part for part in parts if part)


class Bridge(ScreenTurns, RoleplayThreads, HistoryViews):
    """Routes between the mapped Discord channels and the companion service."""

    def __init__(self, config: DiscordConfig, service: Any, registry: ThreadRegistry | None = None,
                 handled: Handled | None = None) -> None:
        self.config = config
        self.service = service
        self.roleplays = registry or ThreadRegistry()  # thread id -> roleplay chat
        self.handled = handled or Handled()  # channel id -> the owner's last message that needs nothing any more
        self.channel: Any | None = None  # the main channel (chat_channel_id); set once the bot is ready
        self.channels: dict[int, Any] = {}  # the other mapped channels, by id
        self.find_channel: Callable[[int], Awaitable[Any | None]] | None = None  # any channel or thread by id; NeuroBot sets it
        self.bot_user_id: int | None = None
        self._caught_up: set[int] = set()  # channels in which every message was seen
        self._arriving: dict[int, set[int]] = {}  # channel id -> messages of the owner that the bot is still taking in
        self._done: dict[int, int] = {}  # channel id -> up to which message the owner's need nothing any more, unless they wait
        self._pending: OrderedDict[str, Any] = OrderedDict()  # request id of our own turn -> its channel
        self._turns: dict[str, Turn] = {}  # request id -> what was asked, while it has no answer
        self._unread: dict[tuple[int, str], tuple[Turn, float]] = {}  # (channel, speaker) -> typed, but not answered, and when
        self._lost_task: asyncio.Task[None] | None = None  # waits for the service to come back
        self._messages: OrderedDict[str, Any] = OrderedDict()  # request id -> the user's message in Discord
        self._typing_tasks: dict[str, asyncio.Task[None]] = {}  # request id -> shows "typing…" in its channel
        self._answered: OrderedDict[str, None] = OrderedDict()  # request ids that got their reply or error
        self._done_events: dict[str, asyncio.Event] = {}  # request id -> set once the turn is answered
        self._logged_no_message = False
        self.voice = VoiceController(VoiceReceiver(config, self.on_speech))
        self.follow = VoiceFollow(config, self.voice, self.report_voice)
        self._reported_voice: tuple[bool, bool, int | None] = (False, False, None)  # what the service knows
        self._speech = 0  # counts spoken replies, so that a slow older one cannot cut off a newer one
        self._speech_tasks: set[asyncio.Task[None]] = set()
        self._transcripts: dict[str, asyncio.Task[None]] = {}  # request id -> posts what was said in the call
        self._transcript_order = asyncio.Lock()  # one after the other, as they were said
        self.watch = ScreenWatch(config.watch)
        self._watch_request: str | None = None  # the last turn /watch sent

    # ---------------------------------------------------- Discord -> service

    def _channel(self, channel_id: int) -> Any:
        return self.channels.get(channel_id, self.channel)

    def _speaker(self, user: Any) -> dict[str, Any]:
        return {"id": str(user.id), "name": user.display_name, "is_owner": user.id == self.config.owner_user_id}

    async def _send_turn(
        self, text: str, channel: Any, speaker: dict[str, Any], *, message: Any = None, chat_id: str | None = None,
        request_id: str | None = None, own: str | None = None, ids: tuple[int, ...] = (), **extra: Any,
    ) -> bool:
        """Send one chat turn, into the channel's chat unless ``chat_id`` is given. The answer comes back to ``channel`` through ``on_event``.

        ``own`` is the part of ``text`` in the user's own words, if there is more in it, and ``ids`` are its messages in Discord.
        """
        # Remembered before sending: the service can broadcast the turn before send_chat returns.
        request_id = request_id or uuid.uuid4().hex
        self._pending[request_id] = channel
        turn = Turn(text, channel, speaker, {"chat_id": chat_id or self.config.chat_for(channel.id), **extra},
                    typed=message is not None and "source" not in extra, own=own, ids=ids)
        if turn.typed:
            turn.at = message.created_at
            turn = self._joined(self._unread.pop((channel.id, speaker["id"]), None), turn)
        if extra.get("source") != "watch":  # its picture would be old
            self._turns[request_id] = turn
        while len(self._pending) > REMEMBERED_REQUESTS:
            self._turns.pop(self._pending.popitem(last=False)[0], None)
        if message is not None:
            self._track(request_id, message)
        if await self._ask(request_id, turn):
            return True
        self._forget([request_id])
        self._keep_unread([turn])
        return False

    async def _ask(self, request_id: str, turn: Turn) -> bool:
        self._start_typing(request_id, turn.channel)
        typed = {"typed": turn.own} if turn.own is not None and turn.own != turn.text else {}
        sent = await self.service.send_chat(
            turn.text, request_id=request_id, speaker=turn.speaker, channel_id=turn.channel.id, **typed, **turn.extra
        )
        return sent is not None

    def _forget(self, request_ids: Iterable[str]) -> list[Turn]:
        """These are answered, or will not be. Returns what is known of them; what was typed waits for the next message."""
        turns = []
        for request_id in request_ids:
            self._stop_typing(request_id)
            self._pending.pop(request_id, None)
            if (turn := self._turns.pop(request_id, None)) is not None:
                turns.append(turn)
        return turns

    def _keep_unread(self, turns: Iterable[Turn]) -> str:
        """Nobody has read these, so what was typed goes along with the next message.

        Returns what to say about it: nothing if nothing was typed, and of several messages what is true of all of them.
        """
        said: set[str] = set()
        for turn in turns:
            if turn.typed:
                key = (turn.channel.id, turn.speaker["id"])
                self._unread[key] = (self._joined(self._unread.pop(key, None), turn), time.monotonic())
                said.add(self._kept(turn.channel, turn.speaker))
        return KEPT_FOR_NOW if KEPT_FOR_NOW in said else KEPT if said else ""

    def _kept(self, channel: Any, speaker: dict[str, Any]) -> str:
        """What to say about a message that the bot itself keeps. It has it in memory only, and a bot that starts anew looks
        only for what the owner wrote in a mapped channel: everything else is gone then."""
        found_again = speaker["is_owner"] and self.config.chat_for(channel.id) is not None
        return KEPT if found_again else KEPT_FOR_NOW

    @staticmethod
    def _joined(earlier: tuple[Turn, float] | None, turn: Turn) -> Turn:
        """``turn`` with what the same person wrote and nobody has read, in the order they wrote it, unless that is too old or
        the same again."""
        if earlier is None or time.monotonic() - earlier[1] > UNREAD_S:
            return turn
        first, last = earlier[0], turn
        if first.at is not None and last.at is not None and first.at > last.at:  # one that the bot missed is found later
            first, last = last, first
        ids, image = first.ids + last.ids, last.extra.get("image") or first.extra.get("image")
        remark = _late_remark(first.at, last.at) if first.at is not None and last.at is not None else []
        if first.text == last.text and not remark:
            return replace(last, ids=ids, extra={**last.extra, "image": image})
        own = [each.text if each.own is None else each.own for each in (first, last)]
        old_picture = [OLD_PICTURE] if remark and image is not None and last.extra.get("image") is None else []
        if first.text.startswith(LATE_START) or not (first.text or old_picture):  # it says so already, or there is nothing left of it
            remark = []
        text = _lines((*remark, *old_picture, first.text, last.text))
        return replace(last, text=text, own=_lines(own), ids=ids, extra={**last.extra, "image": image})

    def _dealt_with(self, channel: Any, ids: Iterable[int]) -> None:
        """These messages of the owner need nothing any more. What is older and still waits keeps the mark behind it."""
        if self.config.chat_for(channel.id) is None:
            return  # nothing is looked for in a roleplay thread
        # Not forgotten while the mark cannot go there: it does once nothing older waits, and the channel is caught up.
        newest = self._done[channel.id] = max((self._done.get(channel.id, 0), *ids))
        if channel.id not in self._caught_up:
            return  # what was missed before these is not known yet, and may become a turn that waits
        waiting = [*self._turns.values(), *(turn for turn, _ in self._unread.values())]
        open_ids = [i for turn in waiting if turn.channel.id == channel.id and turn.speaker["is_owner"] for i in turn.ids]
        open_ids += self._arriving.get(channel.id, ())
        self.handled.mark(channel.id, min(newest, min(open_ids, default=newest + 1) - 1))

    def caught_up(self, channel: Any, newest: int) -> None:
        """What was missed in this channel is found, up to the message ``newest``. What of it became a turn still waits."""
        self._caught_up.add(channel.id)
        self._dealt_with(channel, (newest,))

    def waits_for(self, message: Any) -> bool:
        """Whether this message was asked, or is kept here, and has no answer yet."""
        return any(message.id in turn.ids for turn in (*self._turns.values(), *(turn for turn, _ in self._unread.values())))

    def may_have_missed(self) -> None:
        """There may be messages again that Discord did not send."""
        self._caught_up.clear()

    def arrived(self, message: Any) -> None:
        """Discord has sent this message, but the bot has not taken it in yet: it waits for the one before it, or for what was
        missed. Until ``looked_at`` it keeps the mark behind it, like a turn that waits."""
        if message.author.id == self.config.owner_user_id:
            self._arriving.setdefault(message.channel.id, set()).add(message.id)

    def looked_at(self, message: Any) -> None:
        """The bot is done with taking in this message. If it became a turn, that one still waits for its answer."""
        if message.author.id == self.config.owner_user_id:
            self._arriving.get(message.channel.id, set()).discard(message.id)
            self._dealt_with(message.channel, (message.id,))

    def _start_typing(self, request_id: str, channel: Any) -> None:
        self._done_events[request_id] = done = asyncio.Event()
        self._typing_tasks[request_id] = asyncio.create_task(self._typing_for(request_id, channel, done))

    async def _typing_for(self, request_id: str, channel: Any, done: asyncio.Event) -> None:
        """Show "typing…" until ``done`` (discord.py repeats it every 5 s). Without an answer in time the channel is told."""
        late = False
        try:
            async with channel.typing():
                try:
                    await asyncio.wait_for(done.wait(), TYPING_TIMEOUT_S)
                except asyncio.TimeoutError:
                    log.warning("typing timed out for request_id=%s", request_id)
                    late = True
                    turn = self._turns.pop(request_id, None)  # the user is told to try again, so nobody asks this once more
                    if turn is not None and turn.speaker["is_owner"]:
                        self._dealt_with(channel, turn.ids)
        except (discord.DiscordException, *NETWORK_ERRORS) as exc:  # Forbidden: no Send Messages here
            log.debug("could not show typing (%s)", type(exc).__name__)
        finally:
            self._typing_tasks.pop(request_id, None)
            self._done_events.pop(request_id, None)
        if late and request_id != self._watch_request:  # the answer may still come, and is posted then
            await send(channel, NO_ANSWER)

    def _stop_typing(self, request_id: str) -> None:
        done, task = self._done_events.pop(request_id, None), self._typing_tasks.pop(request_id, None)
        if done is not None:
            done.set()
        if task is not None:
            task.cancel()  # it may still be waiting for Discord to accept the first "typing…"

    def stop_all_typing(self) -> None:
        for request_id in list(self._typing_tasks):
            self._stop_typing(request_id)

    def service_lost(self) -> None:
        """The service is gone, and with it the answers to what was asked. ``service_back`` asks again."""
        self.stop_all_typing()
        if self._turns and self._lost_task is None:
            self._lost_task = asyncio.create_task(self._give_up_later())

    async def _give_up_later(self) -> None:
        await asyncio.sleep(SERVICE_LOST_S)
        self._lost_task = None
        await self._give_up(list(self._turns))

    async def _give_up(self, request_ids: list[str]) -> None:
        """Say once in each channel that there will be no answer."""
        turns = self._forget(request_ids)
        channels = {turn.channel.id: turn.channel for turn in turns}
        # All of them are kept before the first post: while one is posted another answer can come, and the mark must see them wait.
        kept = {channel_id: self._keep_unread(turn for turn in turns if turn.channel.id == channel_id) for channel_id in channels}
        for channel_id, channel in channels.items():
            await send(channel, SERVICE_DOWN + kept[channel_id])

    async def service_back(self) -> None:
        """Connected again. The service drops what it was asked when the connection ends, so it is asked once more."""
        self.stop_waiting()
        await self.report_voice()
        await self._give_up([request_id for request_id, turn in self._turns.items() if turn.again])
        for request_id, turn in list(self._turns.items()):
            turn.again = True  # not a third time: it may be what the service cannot stand
            self._pending[request_id] = turn.channel
            await self._ask(request_id, turn)  # if it is gone again already, ``service_lost`` comes next

    async def send_unread(self, now: datetime | None = None) -> bool:
        """The service is back, so what was typed meanwhile need not wait for the next message. Oldest first, and only once.

        False if the service could not say whether it has it already.
        """
        now = now or datetime.now(timezone.utc)
        waiting = [(key, turn) for key, (turn, _) in self._unread.items() if not turn.again]
        for key, turn in sorted(waiting, key=lambda item: item[1].at or now):
            since = turn.at or now
            try:
                has_it = bool(turn.text) and self._has(await self._entries(turn.extra["chat_id"]), turn.text, since)
            except ServiceUnavailable:
                return False  # gone again: all of them go on waiting
            if (kept := self._unread.get(key)) is None or kept[0] is not turn:
                continue  # it went along with another message meanwhile
            del self._unread[key]
            if has_it or time.monotonic() - kept[1] > UNREAD_S:  # only the connection was gone, and the service went on with it
                if turn.speaker["is_owner"]:
                    self._dealt_with(turn.channel, turn.ids)
                continue
            remark = _late_remark(since, now)
            own = turn.text if turn.own is None else turn.own
            turn = replace(turn, again=True, text=_lines((*remark, turn.text)), own=own)
            request_id = uuid.uuid4().hex
            self._pending[request_id], self._turns[request_id] = turn.channel, turn
            if not await self._ask(request_id, turn):
                self._keep_unread(replace(lost, again=False) for lost in self._forget([request_id]))
        return True

    def stop_waiting(self) -> None:
        if self._lost_task is not None:
            self._lost_task.cancel()
            self._lost_task = None

    def listens_to(self, message: Any) -> bool:
        """Whether this is a person's message in a mapped channel or a roleplay thread."""
        if message.author.id == self.bot_user_id or message.author.bot or message.webhook_id:
            return False
        return self.roleplays.get(message.channel.id) is not None or self.config.chat_for(message.channel.id) is not None

    async def on_message(
        self, message: Any, *, said: str = "", attachments: list[Any] | None = None, before: Sequence[str] = (),
        own_before: Sequence[str] = (), earlier: Sequence[Any] = (),
    ) -> None:
        """A message in Discord -> a chat turn.

        For features: ``said`` is added to what was typed, ``before`` goes in front of it, and ``attachments`` replaces those
        of the message. ``own_before`` is what the user wrote or said themselves of ``before``, which is made of the messages in
        ``earlier``.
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
        if image is None and self._asks_for_screen(message.author.id, f"{typed}\n{said}"):
            image = await take_screenshot()
            if image is None:
                notes.append(SCREENSHOT_FAILED_NOTE)
        text = _lines((*before, typed, said, *described(message), *notes))
        own = _lines((*own_before, typed, said))
        if not text and image is None:
            return  # nothing that she can read
        reply_to = await self._reply_to(message)
        speaker = self._speaker(message.author)
        chat_id = roleplay["chat_id"] if roleplay is not None else None  # None = the channel's own chat
        if not await self._send_turn(text, message.channel, speaker, message=message, chat_id=chat_id, image=image,
                                     reply_to=reply_to, own=own, ids=tuple(each.id for each in (*earlier, message))):
            await send(message.channel, SERVICE_DOWN + self._kept(message.channel, speaker))

    async def on_missed(
        self, messages: list[Any], feature_takes: Callable[[Any], Awaitable[bool]] | None = None, now: datetime | None = None,
        *, read: Callable[[Any], Awaitable[tuple[str, list[Any]]]] | None = None,
    ) -> None:
        """What someone wrote in a channel while the bot was away, oldest first: one turn, unless it was answered after all.

        A single message is offered to ``feature_takes`` first. Of several, ``read`` tells what is said in the files of each, and
        which of its files are left.
        """
        messages = await self._unanswered([message for message in messages if not message.is_system()])
        if not messages:
            return
        *earlier, last = messages
        if not earlier and feature_takes is not None and await feature_takes(last):
            return
        before, own_before = _late_remark(messages[0].created_at, now or datetime.now(timezone.utc)), []
        files: list[Any] = []
        said = ""
        log.info("answering %d message(s) from while the bot was away", len(messages))
        for message in messages:
            said, left = await read(message) if read is not None and earlier else ("", message.attachments)
            files += left
            if message is not last:
                own = [message.clean_content.strip(), said]
                own_before += own
                before += [*own, *described(message)]
        await self.on_message(last, said=said, before=before, own_before=own_before, earlier=earlier, attachments=files)

    async def _unanswered(self, messages: list[Any]) -> list[Any]:
        """Those that come after the last one that the chat has already. Of that one only the answer is missing in the channel: it was
        deleted, or the service has kept it for us and sends it by itself.

        And what was written before that one and is not in the chat: it was found after a newer one was answered, and the bot
        stopped before it was asked. The mark stayed behind it for this (``_dealt_with``). Only with words, because for a
        message that is only files ``_is_there`` guesses. One that got an error which nobody keeps is asked once more with it.
        """
        if not messages:
            return []
        entries = await self._entries(self.config.chat_for(messages[-1].channel.id) or "")
        words = {text for message in messages if (text := message.clean_content.strip())}
        last = next((number for number in range(len(messages), 0, -1) if self._is_there(entries, messages[number - 1], words)), 0)
        waited = [message for message in messages[:max(last - 1, 0)]
                  if message.clean_content.strip() and not self._is_there(entries, message, words)]
        return [*waited, *messages[last:]]

    def _is_there(self, entries: list[dict[str, Any]], message: Any, words: set[str]) -> bool:
        """Whether the chat has this message. ``words`` are the texts that may have become one turn with it."""
        since = message.created_at
        if text := message.clean_content.strip() or _lines(described(message)):
            return self._has(entries, text, since)
        for entry in entries:  # only files: the chat has their names, the picture mark, or what is said in them
            if entry["role"] != "user" or not _is_after(entry["ts"], since):
                continue
            content = entry["content"]
            if any(f"[attachment: {attachment.filename}" in content for attachment in message.attachments):
                return True
            kinds = {str(attachment.content_type or "").split("/")[0] for attachment in message.attachments}
            if "audio" in kinds and VOICE_NOTE in content:
                return True
            # A screenshot has the mark too, so another text than what was written with it is another picture.
            if "image" in kinds and entry.get("image") and (content == IMAGE_ONLY or words.intersection(content.split("\n"))):
                return True
        return False

    async def _entries(self, chat_name: str) -> list[dict[str, Any]]:
        """The messages of a chat, by its id or title. Not by a title that the chat took from its first message."""
        chat = await self._find_chat(chat_name, automatic=False)
        return (await self.service.get_json(f"/history/{quote(chat['chat_id'])}/messages") if chat else None) or []

    @staticmethod
    def _has(entries: list[dict[str, Any]], text: str, since: datetime) -> bool:
        """Whether the user's messages since then have this text, on lines of its own: "ok" is not in "ok thanks"."""
        return any(
            entry["role"] == "user" and f"\n{text}\n" in f"\n{entry['content']}\n" and _is_after(entry["ts"], since)
            for entry in entries
        )

    async def _unarchive(self, thread: Any) -> None:
        """Discord archives a quiet thread; it must be open before we answer in it."""
        if not getattr(thread, "archived", False):
            return
        try:
            await thread.edit(archived=False)
        except (discord.DiscordException, *NETWORK_ERRORS) as exc:  # posting reopens it as well
            log.warning("could not unarchive a roleplay thread (%s)", type(exc).__name__)

    async def on_reaction(self, payload: Any) -> None:
        """Someone put an emoji on a message: if it is one of Neuro's, she remembers it. She does not answer it."""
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
        if message.content in {personality.switched for personality in PERSONALITIES.values()}:
            return  # a switch stays out of the chat, see discord_bot/features/personality.py
        is_owner = payload.user_id == self.config.owner_user_id
        name = owner if is_owner else payload.member.display_name if payload.member is not None else "someone"
        text = f'[{name} reacted {payload.emoji} to your message: "{message.content[:REACTION_QUOTE_CHARS]}"]'
        speaker = {"id": str(payload.user_id), "name": name, "is_owner": is_owner}
        # No request to wait for, and not worth a word in the channel if the service is away.
        await self.service.send_chat(text, chat_id=self.config.chat_for(payload.channel_id), speaker=speaker,
                                     source="discord-reaction", channel_id=payload.channel_id)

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
            async with asyncio.timeout(SEND_TIMEOUT_S):
                await message.add_reaction(emoji)
        except discord.HTTPException as exc:  # not an emoji Discord knows, or no permission
            log.warning("could not add a reaction (HTTP %s)", exc.status)
        except NETWORK_ERRORS as exc:
            log.warning("could not add a reaction (%s)", type(exc).__name__)

    async def _reply_to(self, message: Any) -> dict[str, Any] | None:
        """The message this one answers with Discord's Reply feature, or None if it is not a reply."""
        reference = message.reference
        if reference is None or reference.message_id is None:
            return None
        if getattr(reference, "type", None) == discord.MessageReferenceType.forward:
            return None  # its text comes with the message itself (``described``)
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

    async def _target(self, event: dict[str, Any], source: Any) -> Any:
        """Where an event is posted: the channel that asked, else the channel its chat is mapped to.

        A reply that no bot was there for says in ``channel_id`` where it was asked: this bot may have started after that.
        """
        origin = self._pending.get(str(event.get("request_id")))
        if origin is not None:
            return origin
        if isinstance(asked_in := event.get("channel_id"), int):
            if self.roleplays.get(asked_in) is not None and self.find_channel is not None:
                return await self.find_channel(asked_in) or self.channel
            return self._channel(asked_in)
        if source == "terminal":  # the terminal mirror stays in the main channel, whatever chat is open there
            return self.channel
        return self._channel(self.config.channel_for(event.get("chat_id")))

    async def on_event(self, event: dict[str, Any]) -> None:
        if self.channel is None:
            return
        kind = event.get("type")
        asked: list[Turn] = []
        try:
            await self._handle(event, kind, asked)
        finally:  # also if it could not be posted: the chat has the answer, and asking again gives another one
            for turn in asked:
                if turn.speaker["is_owner"]:
                    self._dealt_with(turn.channel, turn.ids)

    async def _handle(self, event: dict[str, Any], kind: Any, asked: list[Turn]) -> None:
        """``on_event``. The turns that this event ends are added to ``asked``."""
        if kind in ("reply", "error"):
            request_id = str(event.get("request_id"))
            if event.get("request_id") is not None:
                if request_id in self._answered:
                    return  # asked again after a lost connection, while the service was still at it: one answer is enough
                self._answered[request_id] = None
                while len(self._answered) > REMEMBERED_REQUESTS:
                    self._answered.popitem(last=False)
            self._stop_typing(request_id)  # before posting: Discord shows a late one for 10 s
            asked += self._forget(map(str, event.get("merged") or ()))  # earlier messages that are answered by this one
            if (turn := self._turns.pop(request_id, None)) is not None:
                asked.append(turn)
        if kind in ("reply", "proactive"):
            target = await self._target(event, event.get("input_source"))
            self._pending.pop(str(event.get("request_id")), None)
            # Before posting: Discord takes a moment for that.
            if event.get("speak") and self.voice.is_connected() and not self.voice.muted:
                self._speech += 1
                task = asyncio.create_task(self._speak_reply(
                    str(event.get("id")), self._speech, spoken_turn=event.get("input_source") == "discord-voice"
                ))
                self._speech_tasks.add(task)
                task.add_done_callback(self._speech_tasks.discard)
            reply = str(event.get("reply") or "")
            if reply and self._shows(event):
                await self._transcripts_posted(event)
                # Discord fetches a link for its preview, without a click. One that a web page or a file made her write could
                # carry something private out that way.
                await send(target, reply, no_previews=True)
                await self._react(event)
            await self.report_voice(only_changes=True)
        elif kind == "user_message":
            source = str(event.get("source") or "other")
            if source in ("discord", "discord-reaction", "discord-voice") or event.get("request_id") in self._pending:
                return  # already in the channel
            if source == "terminal" and not self.config.mirror_terminal:
                return
            prefix = terminal_prefix(self.config.owner_name) if source == "terminal" else f"[{source}] "
            posted: list[Any] = []
            await send(await self._target(event, source), f"{prefix}{event.get('text') or ''}", posted)
            if posted and event.get("request_id"):
                self._track(str(event["request_id"]), posted[0])
        elif kind == "error" and event.get("request_id") in self._pending:
            code = str(event.get("error") or "error")
            channel = self._pending.pop(event["request_id"])
            if event["request_id"] == self._watch_request:  # nobody asked, so nobody waits for an answer
                log.warning("a watch capture got no answer (%s)", code)
                return
            text = ERROR_TEXT.get(code, f"That didn't work ({code}).")
            if code in UNHEARD:
                text += self._keep_unread(asked)
            elif code not in HOPELESS and any(turn.typed for turn in asked):
                text += KEPT  # the brain has it, and after a restart too, whoever wrote it and wherever
            await self._transcripts_posted(event)
            await send(channel, text)

    # ----------------------------------------------------------------- voice

    async def on_speech(self, user_id: int, name: str, text: str) -> None:
        """Someone who may talk to Neuro said something in the call: a chat turn, answered in the call.

        The transcript is posted alongside: Discord may take a moment for it, or minutes, and she answers aloud without it.
        """
        if self.channel is None:
            return
        chat_id = self.config.voice_chat_id
        channel = self._channel(self.config.channel_for(chat_id))
        speaker = {"id": str(user_id), "name": name, "is_owner": user_id == self.config.owner_user_id}
        request_id = uuid.uuid4().hex
        if self.config.log_voice_transcripts:
            self._transcripts[request_id] = asyncio.create_task(self._post_transcript(request_id, channel, voice_prefix(name) + text))
        image, own = None, text
        if self._asks_for_screen(user_id, text):
            image = await take_screenshot()
            if image is None:
                text = f"{text}\n{SCREENSHOT_FAILED_NOTE}"
        if not await self._send_turn(text, channel, speaker, chat_id=chat_id, request_id=request_id,
                                     image=image, own=own, source="discord-voice"):
            await self._transcripts_posted({"request_id": request_id})
            await send(channel, SERVICE_DOWN)

    async def _post_transcript(self, request_id: str, channel: Any, text: str) -> None:
        posted: list[Any] = []
        try:
            async with self._transcript_order:
                await send(channel, text, posted)
        except Exception as exc:  # noqa: BLE001 - the turn goes on without it
            log.error("could not post what was said in the call (%s)", type(exc).__name__)
        finally:
            if posted:
                self._track(request_id, posted[0])
            del self._transcripts[request_id]

    async def _transcripts_posted(self, event: dict[str, Any]) -> None:
        """Returns once what this event answers stands in the channel, or could not be posted."""
        ids = map(str, (event.get("request_id"), *(event.get("merged") or ())))
        if posts := [self._transcripts[request_id] for request_id in ids if request_id in self._transcripts]:
            await asyncio.wait(posts)

    async def finish_speech(self) -> None:
        """The bot closes: what was said last in the call is still taken in, if that does not take long."""
        ends = time.monotonic() + LAST_WORDS_S
        await self.voice.receiver.finish(LAST_WORDS_S)
        if self._transcripts:
            await asyncio.wait(self._transcripts.values(), timeout=max(0.0, ends - time.monotonic()))

    async def _speak_reply(self, reply_id: str, number: int, *, spoken_turn: bool = False) -> None:
        def wanted() -> bool:  # no newer reply, and not muted in the meantime
            return number == self._speech and not self.voice.muted

        try:
            await self.voice.play_stream(self.service.stream_audio(reply_id), wanted=wanted, spoken_turn=spoken_turn)
        except ServiceUnavailable as exc:
            log.error("no audio for a reply (%s)", exc)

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
            channel = self.voice.channel or channel  # another one if someone moved the bot meanwhile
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
