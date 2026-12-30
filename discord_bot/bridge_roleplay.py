"""The part of ``Bridge`` behind ``/rp``: each roleplay is a thread with a chat of its own."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
import logging
from typing import Any

import discord

from core.history import ROLEPLAY_TITLE_MAX_CHARS, SCENARIO_MAX_CHARS, SCENARIO_PREVIEW_CHARS, one_line
from discord_bot.config import DiscordConfig
from discord_bot.messages import MESSAGE_LIMIT, NO_THREAD, is_thread, send
from discord_bot.rp import Entry, ThreadRegistry
from discord_bot.service_client import ServiceUnavailable

log = logging.getLogger("discord_bot")

RP_ARCHIVE_MINUTES = 10080  # Discord archives a roleplay thread after a week of silence
RP_NOT_A_THREAD = "Not a roleplay thread."
RP_SCENARIO_SIZE = f"A scenario needs 1 to {SCENARIO_MAX_CHARS} characters."


class RoleplayThreads:
    """A base class of ``Bridge``, which has what is declared here."""

    config: DiscordConfig
    service: Any
    roleplays: ThreadRegistry
    _refuses_chats: Callable[[Any, Any], Awaitable[bool]]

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
        await send(thread, f"**{title}**\n_{scenario}_\n\nSet the scene — or I can open it for you.", no_previews=True)
        await respond(f"Roleplay started → {thread.mention}")

    async def rp_status(self, channel: Any, respond: Any) -> None:
        roleplay = self.roleplays.get(channel.id)
        if roleplay is not None:
            await respond(f"Roleplay: {roleplay['title']} (chat {roleplay['chat_id']})")
        else:
            await respond("This thread isn't a roleplay." if is_thread(channel) else "Not in roleplay.")

    async def rp_list(self, user: Any, respond: Any) -> None:
        """``/rp list``: titles and chat ids, private like those of ``/chats``. Owner only."""
        if not await self._refuses_chats(user, respond):
            await respond(await self.rp_list_text())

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
