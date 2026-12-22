"""The bot's voice connection: joining, leaving and playing TTS audio. Listening is in ``voice_receive``."""

from __future__ import annotations

import asyncio
import io
import logging
from typing import Any

import discord

log = logging.getLogger("discord_bot.voice")


class VoiceError(RuntimeError):
    """Joining failed; the message is written for the person who asked."""


class VoiceController:
    """The bot's one voice connection. ``muted`` is /vmute: stay in the call but say nothing."""

    def __init__(self, receiver: Any | None = None) -> None:
        self.receiver = receiver  # voice_receive.VoiceReceiver; None = join deafened
        self.voice_client: Any | None = None  # discord.VoiceClient
        self.muted = False

    def is_connected(self) -> bool:
        return self.voice_client is not None and self.voice_client.is_connected()

    @property
    def channel(self) -> Any | None:
        """The channel the bot is in (it follows when someone moves the bot)."""
        return self.voice_client.channel if self.is_connected() else None

    async def join(self, channel: Any) -> None:
        if self.is_connected():
            raise VoiceError(f"I'm already in {self.channel.name}. Use /leave first.")
        # Without Connect, Discord does not refuse: the attempt just times out after 30 s.
        allowed = channel.permissions_for(channel.guild.me)
        missing = [name for name, ok in (("Connect", allowed.connect), ("Speak", allowed.speak)) if not ok]
        if missing:
            raise VoiceError(f"I need the {' and '.join(missing)} permission in {channel.name}.")
        options = self.receiver.connect_options() if self.receiver is not None else {"self_deaf": True}
        try:
            self.voice_client = await channel.connect(**options)
        except discord.Forbidden:
            raise VoiceError(f"Discord won't let me into {channel.name}. Check Connect and Speak.") from None
        except asyncio.TimeoutError:
            raise VoiceError(f"Joining {channel.name} timed out. Is it full?") from None
        except (discord.DiscordException, RuntimeError, OSError) as exc:  # RuntimeError: PyNaCl is missing
            log.error("could not join a voice channel (%s: %s)", type(exc).__name__, exc)
            raise VoiceError(f"I couldn't join {channel.name}: {exc}") from None
        if self.receiver is not None:
            try:
                self.receiver.start(self.voice_client)
            except discord.DiscordException as exc:  # it can still speak
                log.error("could not start listening (%s: %s)", type(exc).__name__, exc)

    async def leave(self) -> None:
        if self.receiver is not None:
            self.receiver.stop()
        client, self.voice_client, self.muted = self.voice_client, None, False
        if client is not None:
            await client.disconnect(force=True)

    def _stop_playing(self) -> None:
        # On a client that listens, stop() would end the listening too.
        getattr(self.voice_client, "stop_playing", self.voice_client.stop)()

    def toggle_mute(self) -> bool:
        self.muted = not self.muted
        if self.muted and self.is_connected():
            self._stop_playing()
        return self.muted

    async def play_bytes(self, audio: bytes) -> None:
        """Play an audio file (MP3), cutting off whatever is still playing. Failures are only logged."""
        if not self.is_connected():
            return
        if self.voice_client.is_playing():
            self._stop_playing()
        try:
            source = discord.FFmpegPCMAudio(io.BytesIO(audio), pipe=True)
        except (discord.ClientException, OSError) as exc:  # discord.py turns FileNotFoundError into ClientException
            log.error("ffmpeg not found or not runnable: install it (see discord_bot/README.md) (%s)", exc)
            return
        try:
            self.voice_client.play(source)
        except discord.DiscordException as exc:  # e.g. disconnected just now
            source.cleanup()
            log.error("could not play audio in the call (%s)", type(exc).__name__)
