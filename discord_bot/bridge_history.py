"""The part of ``Bridge`` behind ``/chats``, ``/status`` and ``/import``: what the service knows, shown in Discord."""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import quote

import discord

from discord_bot.messages import NO_THREAD, send

log = logging.getLogger("discord_bot")

THREAD_NAME_LIMIT = 100
CHATS_SHOWN = 15
IMPORT_FOOTER = "imported from terminal history"


class HistoryViews:
    """A base class of ``Bridge``, which has what is declared here."""

    service: Any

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

    async def import_chat(self, wanted: str, user_name: str, channel: Any, respond: Any) -> None:
        """Replay a chat into a new public thread of ``channel``. ``respond(text)`` answers the command."""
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
                text = f"**{user_name}:** {text}"
            if not await send(thread, text):
                await send(thread, f"Import stopped after {done} of {len(messages)} messages.")
                return
        await send(thread, f"*{IMPORT_FOOTER}*")
