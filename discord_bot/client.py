"""``NeuroBot``: the Discord client. It wires ``Bridge``, the slash commands and the features to discord.py."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from itertools import count
import logging
import time
from typing import Any

import discord
from discord import app_commands

from discord_bot.bridge import KEPT, KEPT_FOR_NOW, Bridge
from discord_bot.command_log import REPLY_KEY, CommandLog
from discord_bot.commands import add_commands
from discord_bot.config import DiscordConfig
from discord_bot.handled import Handled
from discord_bot.messages import MESSAGE_LIMIT, NETWORK_ERRORS, SERVICE_DOWN
from discord_bot.rp import ThreadRegistry
from discord_bot.service_client import ServiceClient, ServiceUnavailable, backoff_delay

log = logging.getLogger("discord_bot")

CACHED_MESSAGES = 50  # discord.py keeps 1000 by default; what is not cached is fetched when needed
VOICE_SETTLE_S = 1.0  # discord.py updates its voice connection shortly after the gateway event
GUILD_READY_S = 0.5  # discord.py waits this long after the last server before it is ready; its default is 2 s
DISCORD_HOST = ("discord.com", 443)
OFFLINE_S = 60.0  # how long discord.py may try by itself after an outage; it then waits up to 17 minutes between attempts
NETWORK_CHECK_S = 10.0
MISSED_MESSAGES = 20  # how far back the bot looks for what it missed in a channel without a mark
MISSED_FOR = timedelta(hours=24)  # an older message is not answered any more
LOOK_AGAIN_S = 5.0  # after a channel could not be looked through; twice as long before each new try,
LOOK_AGAIN_MAX_S = 600.0  # up to this
SEEN_MESSAGES = 200
IN_ORDER_S = 60.0  # how long a message waits for the one before it: a long voice note must not hold up everything
REMINDER_MARK = "⏰"  # how the posts of discord_bot/features/reminders.py begin


async def network_up() -> bool:
    """Whether Discord can be reached at all."""
    try:
        async with asyncio.timeout(NETWORK_CHECK_S):
            _, writer = await asyncio.open_connection(*DISCORD_HOST)
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    return True


def look_again_delay(attempt: int) -> float:
    """``attempt`` counts from 0."""
    return min(LOOK_AGAIN_MAX_S, LOOK_AGAIN_S * 2 ** min(attempt, 10))


class NeuroBot(discord.Client):
    def __init__(
        self, config: DiscordConfig, service: ServiceClient, registry: ThreadRegistry | None = None, handled: Handled | None = None
    ) -> None:
        intents = discord.Intents.default()  # includes voice_states, which auto voice needs
        intents.message_content = True
        # The model's text must never ping anyone.
        super().__init__(
            intents=intents, allowed_mentions=discord.AllowedMentions.none(), max_messages=CACHED_MESSAGES,
            guild_ready_timeout=GUILD_READY_S,
        )
        self.config = config
        self.service = service
        self.bridge = Bridge(config, service, registry, handled)
        self.bridge.follow.find_owner = self._owner_channel
        self.bridge.find_channel = self._find_channel
        self.command_log = CommandLog(config, service, self.bridge.roleplays)
        self.exit_code = 0
        self._started = False
        self._offline_since: float | None = None  # None: connected to Discord
        self._seen: deque[int] = deque(maxlen=SEEN_MESSAGES)  # ids of the messages that were dealt with
        self._order: dict[int, asyncio.Lock] = {}  # channel id -> held until its message has gone to the service
        self._catching_up = asyncio.Lock()
        self._catch_up_tasks: set[asyncio.Task[None]] = set()
        self._looks = 0  # counts the calls of ``_catch_up``: the last one is the one that tries again
        self._closing = False
        self._ending: asyncio.Task[None] | None = None  # closes the bot after its service task failed
        self._service_task: asyncio.Task[None] | None = None
        self._sync_task: asyncio.Task[None] | None = None
        self._loops: list[Callable[[], Awaitable[None]]] = []  # of the features
        self._loop_tasks: list[asyncio.Task[None]] = []
        self._message_listeners: list[Callable[[Any], Awaitable[Any]]] = []  # of the features
        self._file_readers: list[Callable[[Any], Awaitable[tuple[str, list[Any]]]]] = []  # of the features
        self.tree = app_commands.CommandTree(self)
        self.tree.error(self._on_command_error)
        add_commands(self)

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

    def add_reader(self, reader: Callable[[Any], Awaitable[tuple[str, list[Any]]]]) -> None:
        """Let a feature say what is said in the files of a message, and which files are left: for one of several missed messages."""
        self._file_readers.append(reader)

    @staticmethod
    async def _run_loop(run: Callable[[], Awaitable[None]]) -> None:
        try:
            await run()
        except Exception as exc:  # noqa: BLE001 - a feature must not take the bot down, nor end unnoticed
            log.error("a feature loop has ended (%s)", type(exc).__name__)

    async def _answer(self, interaction: discord.Interaction, run: Any, *, anywhere: bool = False) -> None:
        # History is private: only people who can read a mapped channel may ask for it.
        if not anywhere and self.config.chat_for(interaction.channel_id) is None:
            await interaction.response.send_message("Use this in the companion channel.", ephemeral=True)
            return
        await interaction.response.defer(thinking=True)

        async def respond(text: str, **extra: Any) -> None:  # ``file=discord.File(...)``
            # Without link previews, as in ``Bridge``: the text can be by the model, or from a file.
            await interaction.followup.send(text if len(text) <= MESSAGE_LIMIT else text[: MESSAGE_LIMIT - 1] + "…",
                                            suppress_embeds=True, **extra)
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

    async def login(self, token: str) -> None:
        """As discord.py's, but it waits for the network, which may come up later than the bot when the PC has just started."""
        attempt = 0
        while True:
            try:
                if await network_up():
                    return await super().login(token)
                problem = "no network"
            except NETWORK_ERRORS as exc:
                problem = type(exc).__name__
            if attempt == 0:
                log.warning("cannot log in to Discord yet (%s), trying until it works", problem)
            await asyncio.sleep(backoff_delay(attempt))
            attempt += 1

    async def connect(self, *, reconnect: bool = True) -> None:
        """As discord.py's, which reconnects by itself, but once the network is back after a long outage it does not wait."""
        while True:
            self._offline_since = time.monotonic()
            connection = asyncio.create_task(super().connect(reconnect=reconnect))
            waiting = asyncio.create_task(self._network_back())
            try:
                await asyncio.wait((connection, waiting), return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in (connection, waiting):
                    if not task.done():
                        task.cancel()
                await asyncio.wait((connection, waiting))
            # discord.py stumbles over its own missing connection if the very first attempt fails.
            first_failed = self.ws is None and not connection.cancelled() and isinstance(connection.exception(), AttributeError)
            if not connection.cancelled() and not first_failed:
                return connection.result()
            log.info("the network is back, connecting to Discord again")

    async def _network_back(self) -> None:
        """Returns once discord.py has been offline for ``OFFLINE_S`` although Discord can be reached."""
        while True:
            await asyncio.sleep(NETWORK_CHECK_S)
            since = self._offline_since
            if since is not None and time.monotonic() - since > OFFLINE_S and await network_up():
                return

    async def on_connect(self) -> None:
        self._offline_since = None

    async def on_resumed(self) -> None:  # Discord then sends what was missed by itself
        self._offline_since = None

    async def on_disconnect(self) -> None:
        if self._offline_since is None:
            self._offline_since = time.monotonic()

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
        if self._started:  # discord.py fires this again after a gateway reconnect
            if self.bridge.channel is not None:
                self.bridge.may_have_missed()
                await self._start_catch_up()  # in a new session Discord does not send what was missed
            return
        self._started = True
        try:
            channel = await self._open_channel(self.config.chat_channel_id)
        except discord.DiscordException as exc:
            await self._fail(f"cannot open chat_channel_id ({type(exc).__name__}): check the id and my permissions")
            return
        try:
            await self.service.connect()
            connected = True
        except ServiceUnavailable:
            log.warning("companion service not reachable: start `python -m core.companion_service`. Waiting for it")
            connected = False
        self.bridge.channels = await self._other_channels()
        self.bridge.channel = channel
        self.bridge.bot_user_id = self.user.id if self.user else None
        self._service_task = asyncio.create_task(
            self.service.run(self.bridge.on_event, self._service_back, self.bridge.service_lost)
        )
        self._service_task.add_done_callback(self._service_ended)
        self.bridge.follow.start()
        self._loop_tasks = [asyncio.create_task(self._run_loop(run)) for run in self._loops]
        log.info("bridging the companion service and #%s, plus %d more channel(s)", channel, len(self.bridge.channels))
        if connected:
            await self._start_catch_up()

    def _service_ended(self, task: asyncio.Task[None]) -> None:
        """It runs for ever. Without it the bot would be online but deaf, so it ends, and whatever started it starts it again."""
        if self._closing or task.cancelled():
            return
        exc = task.exception()
        problem = type(exc).__name__ if exc is not None else "it returned"
        self._ending = asyncio.create_task(self._fail(f"the connection to the companion service has ended for good ({problem})"))

    async def _open_channel(self, channel_id: int) -> Any:
        """Tried until it works, unless Discord refuses."""
        for attempt in count():
            try:
                return await self.fetch_channel(channel_id)
            except NETWORK_ERRORS as exc:
                log.warning("cannot open a channel yet (%s)", type(exc).__name__)
                await asyncio.sleep(backoff_delay(attempt))

    async def _find_channel(self, channel_id: int) -> Any | None:
        """A channel or thread, or None if it is gone or cannot be opened now."""
        if (channel := self.get_channel(channel_id)) is not None:
            return channel
        try:
            return await self.fetch_channel(channel_id)
        except (discord.DiscordException, *NETWORK_ERRORS) as exc:
            log.warning("cannot open the channel of a reply (%s)", type(exc).__name__)
            return None

    async def _service_back(self) -> None:
        await self.bridge.service_back()
        self._start_catch_up()  # not awaited: no reply is read before this returns, and a missed voice note takes a while to transcribe

    def _start_catch_up(self) -> asyncio.Task[None]:
        return self._look_in_background(self._catch_up())

    def _look_in_background(self, look: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        """In a task that ``close`` cancels: what it is cut off from must not count as dealt with."""
        task = asyncio.create_task(look)
        self._catch_up_tasks.add(task)
        task.add_done_callback(self._catch_up_tasks.discard)
        return task

    async def _catch_up(self) -> None:
        """Answer what the owner wrote while the bot was away, and what nobody could read while the service was."""
        self._looks = look = self._looks + 1
        left = await self._look_through((self.bridge.channel, *self.bridge.channels.values()))
        if left is not None:
            self._look_in_background(self._look_again(left, look))

    async def _look_through(self, channels: Iterable[Any]) -> list[Any] | None:
        """Returns the channels that could not be looked through, or None if there is nothing left to do."""
        async with self._catching_up:
            failed = [channel for channel in channels if not await self._find_missed(channel)]
            all_sent = await self.bridge.send_unread()
        return None if all_sent and not failed else failed

    async def _look_again(self, left: list[Any], look: int) -> None:
        """What failed once may work a moment later. Without the service ``_service_back`` does it, and a newer look takes over."""
        for attempt in count():
            await asyncio.sleep(look_again_delay(attempt))
            if look != self._looks or not self.service.connected:
                return
            if (still_left := await self._look_through(left)) is None:
                return
            left = still_left

    def _is_an_answer(self, message: Any) -> bool:
        """Whether this shows that the owner's messages before it were read. Only asked in a channel that ``Handled`` does not know.

        A post that says a message was kept shows the opposite: that one had no answer yet.
        """
        if message.author.id != self.bridge.bot_user_id or message.content.endswith((KEPT, KEPT_FOR_NOW)):
            return False
        return not message.content.startswith((SERVICE_DOWN, REMINDER_MARK))

    async def _find_missed(self, channel: Any) -> bool:
        """Ask what the owner wrote in this channel while the bot was away. False if that did not work, but may work later."""
        since = datetime.now(timezone.utc) - MISSED_FOR
        missed: list[Any] = []
        seen_before: tuple[int, ...] = ()
        try:
            handled, newest = self.bridge.handled.get(channel.id), 0
            async with self._in_order(channel.id):
                # Newest first. With a mark the bot reads back to it, or the mark would pass what lies further back.
                async for message in channel.history(limit=MISSED_MESSAGES if handled is None else None):
                    newest = max(newest, message.id)
                    if message.created_at < since:
                        break
                    if message.id <= handled if handled is not None else self._is_an_answer(message):
                        break
                    if message.id not in self._seen and message.author.id == self.config.owner_user_id:
                        missed.append(message)
                seen_before = tuple(self._seen)
                self._seen.extend(message.id for message in missed)
                missed.reverse()
                await self.bridge.on_missed(missed, self._feature_takes, read=self._read_files)
                self.bridge.caught_up(channel, newest)
        except Exception as exc:  # noqa: BLE001 - the rest of the start must go on
            log.warning("could not look for messages from while the bot was away (%s)",
                        exc if isinstance(exc, ServiceUnavailable) else type(exc).__name__)
            # What was not asked is not seen yet: the next look must find it again.
            open_ids = {message.id for message in missed if not self.bridge.waits_for(message)}
            kept = dict.fromkeys(i for i in (*seen_before, *self._seen) if i not in open_ids)
            self._seen = deque(kept, SEEN_MESSAGES)
            return isinstance(exc, (discord.Forbidden, discord.NotFound))  # Discord would say the same again
        return True

    async def _other_channels(self) -> dict[int, Any]:
        """The mapped channels besides the main one; one that cannot be opened is logged and left out."""
        found: dict[int, Any] = {}
        for channel_id in map(int, self.config.channels):
            if channel_id == self.config.chat_channel_id:
                continue
            try:
                found[channel_id] = await self._open_channel(channel_id)
            except discord.DiscordException as exc:
                log.error("cannot open channel %s from [discord] channels (%s): check the id and my permissions",
                          channel_id, type(exc).__name__)
        return found

    async def on_message(self, message: discord.Message) -> None:
        if self.bridge.channel is None or message.id in self._seen:
            return  # before the start is complete: ``_catch_up`` finds it
        self._seen.append(message.id)
        self.bridge.arrived(message)
        async with self._in_order(message.channel.id):
            if not await self._feature_takes(message):
                await self.bridge.on_message(message)
            if not self._closing:  # else a feature may have broken off: the next bot finds the message again
                self.bridge.looked_at(message)

    @asynccontextmanager
    async def _in_order(self, channel_id: int) -> AsyncIterator[None]:
        """One message of a channel at a time, up to the service: a picture takes longer than the short text after it."""
        lock = self._order.setdefault(channel_id, asyncio.Lock())
        try:
            async with asyncio.timeout(IN_ORDER_S):
                await lock.acquire()
        except TimeoutError:
            log.warning("a message did not wait any longer for the one before it")
            lock = None
        try:
            yield
        finally:
            if lock is not None:
                lock.release()

    async def _read_files(self, message: Any) -> tuple[str, list[Any]]:
        """What is said in the files of a message, and the files that are left."""
        for reader in self._file_readers:
            try:
                said, left = await reader(message)
            except Exception as exc:  # noqa: BLE001 - a feature must not cost the user the answer
                log.error("a file reader failed (%s)", type(exc).__name__)
                continue
            if said:
                return said, left
        return "", message.attachments

    async def _feature_takes(self, message: Any) -> bool:
        for listener in self._message_listeners:
            try:
                if await listener(message):
                    return True
            except Exception as exc:  # noqa: BLE001 - a feature must not cost the user the answer
                log.error("a message listener failed (%s)", type(exc).__name__)
        return False

    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        if self.bridge.channel is not None:
            await self.bridge.on_reaction(payload)

    async def on_voice_state_update(self, member: Any, before: Any, after: Any) -> None:
        """Someone may move the bot or throw it out of the call: the service must hear about it."""
        if member.id == self.bridge.bot_user_id and before.channel != after.channel:
            await asyncio.sleep(VOICE_SETTLE_S)
            await self.bridge.follow.forget_ended_call()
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
        self._closing = True
        await self.bridge.follow.stop()
        await self.bridge.watch.stop()
        for task in (self._sync_task, self._service_task, *self._loop_tasks):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        while self._catch_up_tasks:
            task = self._catch_up_tasks.pop()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if self.bridge.voice.voice_client is not None:
            await self.bridge.leave_voice()  # before the socket closes
        await self.bridge.finish_speech()
        await self.service.close()
        self.bridge.stop_waiting()
        self.bridge.stop_all_typing()
        await super().close()
