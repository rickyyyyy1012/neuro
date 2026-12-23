"""``NeuroBot``: the Discord client. It wires ``Bridge``, the slash commands and the features to discord.py."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
from typing import Any

import discord
from discord import app_commands

from discord_bot.bridge import Bridge
from discord_bot.command_log import REPLY_KEY, CommandLog
from discord_bot.commands import add_commands
from discord_bot.config import DiscordConfig
from discord_bot.messages import MESSAGE_LIMIT, SERVICE_DOWN
from discord_bot.rp import ThreadRegistry
from discord_bot.service_client import ServiceClient, ServiceUnavailable

log = logging.getLogger("discord_bot")

CACHED_MESSAGES = 50  # discord.py keeps 1000 by default; what is not cached is fetched when needed
VOICE_SETTLE_S = 1.0  # discord.py updates its voice connection shortly after the gateway event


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
