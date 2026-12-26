"""Auto voice follow: the bot joins, moves and leaves voice together with the owner. Nothing is posted, only logged."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
import time
from typing import Any

import discord

from discord_bot.config import DiscordConfig
from discord_bot.voice import VoiceController, VoiceError

log = logging.getLogger("discord_bot.voice_follow")

RECONCILE_S = 25.0  # how often a missed event, or the bot being kicked, is noticed
RECONNECT_S = 40.0  # how long discord.py may try to repair a lost connection; one attempt of it takes 30 s
RETRY_S = 60.0  # a channel the bot could not join is left alone for this long


class VoiceFollow:
    """Decides when the bot changes channel; ``VoiceController`` does it.

    Where the owner is, is always read from ``find_owner`` with the lock held, never taken from an event: joining takes
    seconds, and the owner may have moved on by the time an event gets its turn.
    """

    def __init__(
        self,
        config: DiscordConfig,
        voice: VoiceController,
        report: Callable[[], Awaitable[None]],
        *,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.voice = voice
        self.enabled = config.auto_voice  # /autovoice changes this, until the bot restarts
        self.find_owner: Callable[[], Any | None] = lambda: None  # the owner's voice channel; NeuroBot sets it
        self.lock = asyncio.Lock()  # one join or leave at a time, also for /join and /leave
        self.suppressed_owner_channel_id: int | None = None  # not followed while the owner stays in this channel
        self._failed: dict[int, tuple[float, str]] = {}  # channel id -> when to try again, and what went wrong
        self._lost: Any | None = None  # the voice client that discord.py is reconnecting
        self._lost_until = 0.0  # when to stop waiting for it
        self._report, self._sleep, self._clock = report, sleep, clock
        self._task: asyncio.Task[None] | None = None

    @property
    def active(self) -> bool:
        return self.enabled and self.config.voice_enabled and self.config.owner_user_id != 0

    # ----------------------------------------------------- /join and /leave

    def left_by_hand(self) -> None:
        """/leave: stay out for as long as the owner stays where they are. Call it before waiting for the lock."""
        channel = self.find_owner()
        self.suppressed_owner_channel_id = channel.id if channel is not None else None

    def joined_by_hand(self, joined: Any) -> None:
        """/join ends the suppression. Sent to another channel than the owner's, the bot stays there until they move."""
        channel = self.find_owner()
        elsewhere = channel is not None and channel.id != joined.id
        self.suppressed_owner_channel_id = channel.id if elsewhere else None

    # ------------------------------------------------------------- following

    async def owner_moved(self, before: Any | None, after: Any | None) -> None:
        """The owner joined, left or changed channel. Either is None for "not in voice"."""
        self.suppressed_owner_channel_id = None
        await self._sync(left=before.guild if after is None and before is not None else None)

    async def reconcile(self) -> None:
        """Join the owner if the bot is not with them. Never leaves a call the owner is not in: friends may use it."""
        await self._sync()

    async def forget_ended_call(self) -> None:
        """The bot was thrown out, or its channel is gone: nothing of the call may stay in memory."""
        async with self.lock:
            self._forget_ended_call()

    def _forget_ended_call(self) -> bool:
        if not self.voice.forget_ended():
            return False
        self._lost = None
        if self.find_owner() is None:  # else it may come back by itself, and must then be as quiet as before
            self.voice.muted = False
        log.info("the call has ended")
        return True

    async def _sync(self, left: Any | None = None) -> None:
        async with self.lock:
            if self._forget_ended_call():  # also for one that ended without an event
                await self._report()
            channel = self.find_owner()
            if channel is None:
                self.suppressed_owner_channel_id = None
                # guild.voice_client is also set while discord.py is reconnecting.
                if self.active and left is not None and left.voice_client is not None:
                    await self._leave()
                    log.info("left voice: the owner left")
            elif self.active and self._may_follow(channel):
                await self._go_to(channel)

    def _may_follow(self, channel: Any) -> bool:
        if channel.type is not discord.ChannelType.voice or channel == channel.guild.afk_channel:
            return False  # a stage, or the AFK channel
        return channel.id != self.suppressed_owner_channel_id

    async def _go_to(self, channel: Any) -> None:
        here = self.voice.channel
        if here is not None and here.id == channel.id:
            if self._lost is not None:  # it is back: the service may have heard that we were gone
                self._lost = None
                await self._report()
            return
        if channel.guild.voice_client is not None:
            if self._is_reconnecting(channel):
                return
            muted = self.voice.muted
            await self._leave()
            self.voice.muted = muted  # leaving clears /vmute, but this is only a move
        retry_at, last_problem = self._failed.get(channel.id, (0.0, ""))
        if self._clock() < retry_at:
            return
        try:
            await self.voice.join(channel)
        except VoiceError as exc:
            self._failed[channel.id] = (self._clock() + RETRY_S, str(exc))
            # The same problem every minute is not news.
            log.log(logging.DEBUG if str(exc) == last_problem else logging.WARNING,
                    "could not follow the owner: %s Trying again every %.0f s.", exc, RETRY_S)
            return
        self._failed.pop(channel.id, None)
        await self._report()
        log.info("joined %s: the owner is there", channel.name)

    def _is_reconnecting(self, channel: Any) -> bool:
        """Whether to let discord.py repair its lost connection to this channel.

        Leaving does not stop its attempt: when that times out, it would throw the bot out of the call it has just joined.
        """
        client = channel.guild.voice_client
        if client.is_connected() or client.channel is None or client.channel.id != channel.id:
            return False
        if client is not self._lost:
            self._lost, self._lost_until = client, self._clock() + RECONNECT_S
        return self._clock() < self._lost_until

    async def _leave(self) -> None:
        self._lost = None
        await self.voice.leave()
        await self._report()

    # ------------------------------------------------------------- the timer

    def start(self) -> None:
        """Check now (the owner may already be in a call), and then every ``RECONCILE_S``."""
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self.enabled = False  # an event that is still waiting for the lock must not join any more
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _loop(self) -> None:
        while True:
            try:
                await self.reconcile()
            except Exception as exc:  # noqa: BLE001 - one bad check must not end the following
                log.error("a voice check failed (%s)", type(exc).__name__)
            await self._sleep(RECONCILE_S)

    def status_text(self) -> str:
        if not self.active:
            return "auto voice off"
        return "auto voice on" if self.suppressed_owner_channel_id is None else "auto voice on, paused until you change channel"
