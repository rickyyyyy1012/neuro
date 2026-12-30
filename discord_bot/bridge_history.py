"""The part of ``Bridge`` behind ``/chats``, ``/status`` and ``/import``: what the service knows, shown in Discord."""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import quote

import discord

from discord_bot.config import DiscordConfig
from discord_bot.messages import NO_THREAD, send

log = logging.getLogger("discord_bot")

THREAD_NAME_LIMIT = 100
CHATS_SHOWN = 15
IMPORT_FOOTER = "imported from terminal history"
CHATS_OWNER_ONLY = "Only my owner can see the saved chats."
CHATS_NO_OWNER = "Saved chats are locked until `owner_user_id` is set under [discord] in config.toml."


class HistoryViews:
    """A base class of ``Bridge``, which has what is declared here."""

    config: DiscordConfig
    service: Any

    async def _refuses_chats(self, user: Any, respond: Any) -> bool:
        """The saved chats, and what they are called, are the owner's: tell anyone else so, and return True."""
        owner = self.config.owner_user_id
        if owner and user.id == owner:
            return False
        await respond(CHATS_OWNER_ONLY if owner else CHATS_NO_OWNER)
        return True

    async def _find_chat(self, wanted: str, *, automatic: bool) -> dict[str, Any] | None:
        """A chat by id, or by title (newest first, case ignored).

        ``automatic`` says whether a title counts that a chat took from its first message. It does for the owner, who names a chat
        as ``/chats`` shows it. It does not for the chat of a channel: the service never finds that one by such a title either, and
        a chat that began with the very words of the channel's title would be read in its place.
        """
        chats = await self.service.get_json("/history/list") or []
        wanted = wanted.strip()
        for chat in chats:
            if chat["chat_id"] == wanted:
                return chat
        # A service that does not say how a chat got its title is an older one: it has no automatic titles.
        titled = (chat for chat in chats if automatic or not chat.get("auto_title"))
        return next((chat for chat in titled if chat["title"].lower() == wanted.lower()), None)

    async def chats(self, user: Any, respond: Any) -> None:
        """``/chats``. Owner only."""
        if not await self._refuses_chats(user, respond):
            await respond(await self.chats_text())

    async def chats_text(self) -> str:
        chats = await self.service.get_json("/history/list") or []
        if not chats:
            return "No chats yet."
        lines = [f"`{c['chat_id']}` {c['title']} ({c['message_count']} messages)" for c in chats[:CHATS_SHOWN]]
        return "\n".join(lines)

    async def status_text(self) -> str:
        status = await self.service.get_json("/status") or {}
        mood = status.get("mood") or {}
        requests = status.get("requests") or {}
        if len(requests) > 1:  # each model has a limit of its own
            today = "".join(f"\n- {model}: {count} / {status.get('model_limit', '?')}" for model, count in requests.items())
        else:
            today = f" {status.get('ok_count', '?')} / {status.get('daily_limit', '?')}"
        return (
            f"Requests today:{today}\n"
            f"Model: {status.get('model') or 'unknown'}\n"
            f"Mood: energy {float(mood.get('energy', 0)):.2f}, mischief {float(mood.get('mischief', 0)):.2f}"
        )

    async def import_chat(self, user: Any, wanted: str, channel: Any, respond: Any) -> None:
        """Replay a chat into a new public thread of ``channel``. ``respond(text)`` answers the command. Owner only."""
        if await self._refuses_chats(user, respond):
            return
        chat = await self._find_chat(wanted, automatic=True)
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
                text = f"**{user.display_name}:** {text}"
            if not await send(thread, text, no_previews=True):  # nobody clicked on the links in it
                await send(thread, f"Import stopped after {done} of {len(messages)} messages.")
                return
        await send(thread, f"*{IMPORT_FOOTER}*")
