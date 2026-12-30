"""Voice notes: an audio file in a mapped channel is transcribed on this PC and becomes an ordinary chat turn."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
from pathlib import PurePath
import time
from typing import Any

import discord

from core.config import AppConfig
from discord_bot.voice_receive import Whisper

log = logging.getLogger("discord_bot.voice_notes")

EXTENSIONS = (".ogg", ".opus", ".mp3", ".wav", ".m4a")
PREFIX = "[voice note] "
NOT_HEARD = "couldn't hear that voice note"
UNHEARD_NOTE = "(you could not make out what is said in it)"  # to the model, for one among several messages
UNLOAD_AFTER_S = 120.0
CHECK_INTERVAL_S = 10.0


class VoiceNotes:
    """Turns audio attachments into text, one message at a time.

    It borrows the model of the voice call while there is one. Otherwise it loads its own, and frees it again
    after ``UNLOAD_AFTER_S`` without a voice note.
    """

    def __init__(
        self,
        bot: Any,
        get_config: Callable[[], AppConfig],
        *,
        whisper: Whisper | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.bot, self.get_config, self.clock = bot, get_config, clock
        self.whisper = whisper or Whisper(bot.config.whisper_model)
        self._lock = asyncio.Lock()  # held from the download to the text
        self._last_used = 0.0
        self._closing = False

    def is_voice_note(self, attachment: Any) -> bool:
        return (
            PurePath(attachment.filename).suffix.lower() in EXTENSIONS
            and 0 < attachment.size <= self.get_config().voice_notes.max_mb * 1024 * 1024
        )

    async def on_message(self, message: Any) -> bool:
        """The bot's message listener. True = the message is dealt with."""
        if not self.get_config().voice_notes.enabled or not self.bot.bridge.listens_to(message) or message.is_system():
            return False
        audio = [a for a in message.attachments if self.is_voice_note(a)]
        if not audio:
            return False
        others = [a for a in message.attachments if a not in audio]
        typing = asyncio.create_task(self._typing(message.channel))
        try:
            async with self._lock:
                texts = [await self._transcribe(attachment) for attachment in audio]
        finally:
            typing.cancel()
        if self._closing:
            return True  # broken off, and nobody marks it as handled now: the next bot finds it again
        if not all(texts):
            await self._say_not_heard(message.channel)
        heard = " ".join(filter(None, texts))
        if heard or others or message.clean_content.strip():
            await self.bot.bridge.on_message(message, said=PREFIX + heard if heard else "", attachments=others)
        return True

    async def read(self, message: Any) -> tuple[str, list[Any]]:
        """For one of several messages that the bot missed: what is said in its voice notes, and its other files."""
        audio = [a for a in message.attachments if self.is_voice_note(a)] if self.get_config().voice_notes.enabled else []
        if not audio:
            return "", message.attachments
        async with self._lock:
            texts = [await self._transcribe(attachment) for attachment in audio]
        heard = " ".join(filter(None, texts))
        return PREFIX + (heard or UNHEARD_NOTE), [a for a in message.attachments if a not in audio]

    async def _transcribe(self, attachment: Any) -> str:
        """What is said in the attachment, or "" if that did not work out. The text itself is never logged."""
        log.info("transcribing a voice note: %s", attachment.filename)
        try:
            data = await attachment.read()
            return await asyncio.to_thread(
                self.whisper.transcribe_file, data, model=self._model_of_the_call(), stopped=lambda: self._closing
            )
        except Exception as exc:  # noqa: BLE001 - Discord, a broken file, a missing package or model
            log.error("could not transcribe %s (%s)", attachment.filename, type(exc).__name__)
            return ""
        finally:
            self._last_used = self.clock()

    def _model_of_the_call(self) -> Any | None:
        """The voice receiver's model if it is loaded. It may leave the call meanwhile: that only drops its own reference."""
        whisper = getattr(self.bot.bridge.voice.receiver, "whisper", None)
        return whisper.loaded if whisper is not None else None

    async def _typing(self, channel: Any) -> None:
        """Show "typing…" until cancelled. Never worth more than a log line."""
        try:
            async with channel.typing():
                await asyncio.Event().wait()
        except (discord.DiscordException, OSError, asyncio.TimeoutError) as exc:
            log.debug("could not show typing (%s)", type(exc).__name__)

    async def _say_not_heard(self, channel: Any) -> None:
        try:
            await channel.send(NOT_HEARD)
        except (discord.DiscordException, OSError, asyncio.TimeoutError) as exc:
            log.error("could not answer a voice note (%s)", type(exc).__name__)

    def unload_if_idle(self) -> None:
        idle_s = self.clock() - self._last_used
        if self.whisper.loaded is not None and not self._lock.locked() and idle_s >= UNLOAD_AFTER_S:
            self.whisper.unload()
            log.info("unloaded the Whisper model")

    async def run(self) -> None:
        """The bot's loop: started once it is connected, cancelled when it closes."""
        try:
            while True:
                await asyncio.sleep(CHECK_INTERVAL_S)
                self.unload_if_idle()
        finally:
            self._closing = True
            self.whisper.unload()


def setup(bot: Any, get_config: Callable[[], AppConfig]) -> None:
    notes = VoiceNotes(bot, get_config)
    bot.add_listener(notes.on_message, "on_message")
    bot.add_reader(notes.read)
    bot.add_loop(notes.run)
