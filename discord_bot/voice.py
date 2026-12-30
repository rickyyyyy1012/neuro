"""The bot's voice connection: joining, leaving and playing TTS audio. Listening is in ``voice_receive``."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
import logging
import subprocess
import threading
import time
from typing import Any

import discord

log = logging.getLogger("discord_bot.voice")


FRAME_BYTES = 3840  # 20 ms of 48 kHz stereo, 16 bit
MOVED_S = 35.0  # how long discord.py may take to join the channel that the bot was moved to; it gives up after 30 s
MOVED_CHECK_S = 0.1
CLEAN_UP_S = 3.0  # Discord normally confirms at once that the bot has left
STALL_S = 5.0  # an audio stream that brings nothing for this long is over (Fish pauses for up to 1 s)
# Without the first line ffmpeg reads 0.4 s of audio before it puts out anything.
FFMPEG_ARGS = (
    "-f", "mp3", "-probesize", "32", "-analyzeduration", "0", "-loglevel", "error",
    "-i", "pipe:0", "-f", "s16le", "-ar", "48000", "-ac", "2", "-flush_packets", "1", "pipe:1",
)


class VoiceError(RuntimeError):
    """Joining failed; the message is written for the person who asked."""


class StreamSource(discord.AudioSource):
    """PCM that is still being decoded. The event loop fills it, discord.py's player thread reads it.

    ``read`` never blocks, so stopping works at once. If the audio does not come fast enough it returns silence: the player
    would otherwise make up for the lost time by playing too fast.
    """

    def __init__(self) -> None:
        self._pcm = bytearray()
        self._lock = threading.Lock()
        self._finished = False
        self._loop = asyncio.get_running_loop()
        self.stopped = asyncio.Event()  # the player is done with it, at the end or because it was stopped

    def feed(self, pcm: bytes) -> None:
        with self._lock:
            self._pcm += pcm

    def finish(self) -> None:
        """No more audio is coming; what is there is still played."""
        with self._lock:
            self._finished = True

    def read(self) -> bytes:
        with self._lock:
            if len(self._pcm) >= FRAME_BYTES or self._finished:
                frame = bytes(self._pcm[:FRAME_BYTES])
                del self._pcm[:FRAME_BYTES]
                return frame.ljust(FRAME_BYTES, b"\0") if frame else b""
        return bytes(FRAME_BYTES)

    def cleanup(self) -> None:  # called in the player thread, and by the garbage collector
        try:
            self._loop.call_soon_threadsafe(self.stopped.set)
        except RuntimeError:  # the loop is closed: the bot is going down
            pass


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
            self.voice_client = await self._connect(channel, options)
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

    async def _connect(self, channel: Any, options: dict[str, Any]) -> Any:
        """``channel.connect``, but a failed one leaves no client with the server: discord.py would refuse every other join."""
        guild = channel.guild
        try:
            try:
                return await channel.connect(**options)
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():  # type: ignore[union-attr]
                    raise  # it is this task that is to end
            log.info("someone moved the bot while it was joining %s", channel.name)
            return await self._after_move(guild)
        except BaseException:
            client = guild.voice_client
            if client is not None and client is not self.voice_client:  # ours may be one that discord.py is reconnecting
                try:
                    async with asyncio.timeout(CLEAN_UP_S):
                        await client.disconnect(force=True)
                except Exception as exc:  # noqa: BLE001 - what went wrong first is what counts
                    log.warning("could not end a failed join properly (%s)", type(exc).__name__)
            raise

    @staticmethod
    async def _after_move(guild: Any) -> Any:
        """The client once it is in the channel that the bot was moved to.

        discord.py then cancels the attempt that ``connect`` waits for, and makes another one by itself. Leaving does not stop that
        one: when it times out, it would throw the bot out of the call it has joined since. So it is waited for.
        """
        async with asyncio.timeout(MOVED_S):
            while (client := guild.voice_client) is not None:
                if client.is_connected():
                    return client
                await asyncio.sleep(MOVED_CHECK_S)
        raise RuntimeError("someone moved me while I was joining")

    async def leave(self) -> None:
        if self.receiver is not None:
            self.receiver.stop()
        client, self.voice_client, self.muted = self.voice_client, None, False
        if client is not None:
            await client.disconnect(force=True)

    def forget_ended(self) -> bool:
        """Free what listening needs if Discord ended the call and discord.py is done with it, without a ``leave``. True if so."""
        client = self.voice_client
        # While discord.py reconnects, the server still has the client.
        if client is None or client.is_connected() or client.channel is None or client.channel.guild.voice_client is not None:
            return False
        if self.receiver is not None:
            self.receiver.stop()
        self.voice_client = None
        return True

    def _stop_playing(self) -> None:
        # On a client that listens, stop() would end the listening too.
        getattr(self.voice_client, "stop_playing", self.voice_client.stop)()

    def toggle_mute(self) -> bool:
        self.muted = not self.muted
        if self.muted and self.is_connected():
            self._stop_playing()
        return self.muted

    async def play_stream(
        self, chunks: AsyncIterator[bytes], *, wanted: Callable[[], bool] = lambda: True, spoken_turn: bool = False
    ) -> None:
        """Play an MP3 while it is still arriving, cutting off whatever is playing as soon as there is something to hear.

        Returns when everything is decoded (the end of it is then still playing) or the playback was stopped; ``chunks`` is
        closed and ffmpeg gone in either case. ``wanted`` is asked before the playback starts. What ``chunks`` raises is raised
        here, after what had arrived was handed to the player. ``spoken_turn``: it answers something said in the call.
        """
        asked = time.monotonic()
        process: asyncio.subprocess.Process | None = None
        source = StreamSource()
        tasks: list[asyncio.Task[Any]] = []
        try:
            first = await anext(chunks, b"")
            if not first or not wanted() or not self.is_connected():
                return
            try:
                process = await asyncio.create_subprocess_exec(
                    "ffmpeg", *FFMPEG_ARGS, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except OSError as exc:
                log.error("ffmpeg not found or not runnable: install it (see discord_bot/README.md) (%s)", exc)
                return
            feeding = asyncio.create_task(self._feed(first, chunks, process.stdin))
            stopped = asyncio.create_task(source.stopped.wait())
            tasks = [feeding, stopped]
            started = False
            while pcm := await self._unless(stopped, process.stdout.read(65536)):
                source.feed(pcm)
                if not started:
                    if not wanted() or not self._start(source):
                        return
                    started = True
                    self._log_timing(asked, spoken_turn)
            if not stopped.done():
                await feeding  # raises what went wrong there
        finally:
            source.finish()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if process is not None:
                if process.returncode is None:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                await process.wait()
            await chunks.aclose()  # type: ignore[attr-defined]

    @staticmethod
    async def _unless(stopped: asyncio.Task[Any], reading: Any) -> bytes:
        """What ``reading`` returns, or b"" if the playback is stopped first."""
        task = asyncio.ensure_future(reading)
        try:
            await asyncio.wait({task, stopped}, return_when=asyncio.FIRST_COMPLETED)
            return b"" if stopped.done() else task.result()
        finally:
            task.cancel()

    @staticmethod
    async def _feed(first: bytes, chunks: AsyncIterator[bytes], stdin: asyncio.StreamWriter) -> None:
        """Pass the MP3 on to ffmpeg. However it ends, ffmpeg gets the end of its input and so ends too."""
        chunk = first
        try:
            while chunk:
                stdin.write(chunk)
                await stdin.drain()
                async with asyncio.timeout(STALL_S):
                    chunk = await anext(chunks, b"")
        except TimeoutError:
            log.warning("the audio of a reply stopped coming: the rest is left out")
        except (BrokenPipeError, ConnectionResetError):
            log.warning("ffmpeg ended early")
        finally:
            stdin.close()

    def _start(self, source: StreamSource) -> bool:
        if not self.is_connected():
            return False
        if self.voice_client.is_playing():
            self._stop_playing()
        try:
            self.voice_client.play(source)
        except discord.DiscordException as exc:  # e.g. disconnected just now
            log.error("could not play audio in the call (%s)", type(exc).__name__)
            return False
        return True

    def _log_timing(self, asked: float, spoken_turn: bool) -> None:
        """How long someone in the call waited for the answer, and for what."""
        now = time.monotonic()
        turn = self.receiver.take_turn() if spoken_turn and self.receiver is not None else None
        if turn is None:
            log.info("first audio after %.2f s", now - asked)
            return
        log.info("spoken turn: transcription %.2f s, answer %.2f s, first audio %.2f s, together %.2f s after the pause",
                 turn.heard - turn.ended, asked - turn.heard, now - asked, now - turn.ended)
