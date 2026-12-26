"""Writes slash commands and what came of them into the chat's history, so that Neuro remembers them.

One command is two messages: the user's ``/remind in duration=5m text=tea`` and Neuro's answer. The service appends them
(``POST /history/append``) without asking the model. A command is only recorded where the bot also listens: in a mapped
channel, or, with ``[discord] record_commands_in_roleplay``, in a roleplay. Failing to record one is worth a log line only.
A command can stay out of the history with ``UNRECORDED_KEY``. A reminder that was posted in a channel is one message of Neuro's.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import quote

import discord

from core.history import ROLEPLAY_MODE
from discord_bot.config import DiscordConfig
from discord_bot.rp import ThreadRegistry
from discord_bot.service_client import ServiceUnavailable

log = logging.getLogger("discord_bot.commands")

ARGS_MAX_CHARS = 200
REPLY_MAX_CHARS = 800
REPLY_KEY = "neuro_reply"  # in ``interaction.extras``: what the bot answered
UNRECORDED_KEY = "neuro_unrecorded"  # the same place: True keeps the command out of the history
_PLACEHOLDER = re.compile(r"(?:.{1,40} is )?thinking(?:\.{3}|…)?", re.IGNORECASE)


def cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _value(value: Any) -> str:
    if isinstance(value, discord.Attachment):
        return f"file:{value.filename}"
    for name in ("display_name", "name"):  # a member, a channel, a role
        if isinstance(found := getattr(value, name, None), str):
            return found
    return " ".join(str(value).split())


def command_line(interaction: Any, command: Any) -> str:
    """``/search weather`` for a single option, ``/remind in duration=5m text=tea`` for several.

    The chat history is shared: with ``private=True`` the text of a command stays out of it.
    """
    options = [(name, value) for name, value in interaction.namespace if value is not None]
    if ("private", True) in options:
        options = [(name, "(private)" if name == "text" else value) for name, value in options]
    if len(options) == 1:
        args = _value(options[0][1])
    else:
        args = " ".join(
            _value(value) if isinstance(value, discord.Attachment) else f"{name}={_value(value)}" for name, value in options
        )
    return f"/{command.qualified_name} {cut(args, ARGS_MAX_CHARS)}".rstrip()


async def reply_text(interaction: Any, line: str) -> str:
    """What the bot answered. Every command answers through ``NeuroBot._answer``, which notes it; else Discord is asked."""
    text = str(interaction.extras.get(REPLY_KEY) or "").strip()
    if not text:
        try:
            text = str((await interaction.original_response()).content or "").strip()
        except (discord.DiscordException, OSError, TimeoutError) as exc:
            log.debug("no original response to a command (%s)", type(exc).__name__)
    if not text or _PLACEHOLDER.fullmatch(text):
        text = f"Ran {line}."
    return cut(text, REPLY_MAX_CHARS)


class CommandLog:
    def __init__(self, config: DiscordConfig, service: Any, roleplays: ThreadRegistry) -> None:
        self.config, self.service, self.roleplays = config, service, roleplays

    async def completed(self, interaction: Any, command: Any) -> None:
        await self._record(interaction, command, None)

    async def failed(self, interaction: Any, command: Any, error: str) -> None:
        await self._record(interaction, command, f"[error] {error}")

    def _chat(self, channel_id: int | None) -> str | None:
        """The chat of the channel or thread, or None if nothing is recorded there."""
        roleplay = self.roleplays.get(channel_id)
        if roleplay is not None:
            return roleplay["chat_id"] if self.config.record_commands_in_roleplay else None
        if channel_id == self.config.chat_channel_id:
            return self.config.chat_for(channel_id) or self.config.active_chat_id
        return self.config.chat_for(channel_id)

    async def _is_roleplay(self, chat: str) -> bool:
        """A mapped channel can point at a roleplay by its id. A title never does, and gives a 404 here."""
        meta = await self.service.get_json(f"/rp/meta/{quote(chat, safe='')}")
        return isinstance(meta, dict) and meta.get("mode") == ROLEPLAY_MODE

    async def reminded(self, channel_id: int, user_id: int, text: str) -> None:
        """A reminder was posted in this channel, so Neuro knows what "done" is about. Never call it with a private one."""
        try:
            chat = self.config.chat_for(channel_id)
            if chat is None or await self._is_roleplay(chat):
                return
            is_owner = user_id == self.config.owner_user_id
            await self._append(chat, {"id": str(user_id), "name": self.config.owner_name if is_owner else "", "is_owner": is_owner},
                               [{"role": "assistant", "content": f"⏰ reminder: {text}"}], "a posted reminder")
        except Exception as exc:  # noqa: BLE001 - the reminder itself is posted
            log.warning("a posted reminder was not recorded (%s)", type(exc).__name__)

    async def _append(self, chat: str, speaker: dict[str, Any], turns: list[dict[str, str]], what: str) -> None:
        # Not tried again: after a timeout it may have been written, and would then be there twice.
        saved = await self.service.post_json("/history/append", {"chat_id": chat, "speaker": speaker, "turns": turns})
        if saved is None:
            log.warning("%s was not recorded: the companion service is older than the bot, restart it", what)

    async def _record(self, interaction: Any, command: Any, reply: str | None) -> None:
        if not self.config.record_commands or interaction.user.bot or interaction.extras.get(UNRECORDED_KEY):
            return
        chat = self._chat(interaction.channel_id)
        if chat is None:
            log.debug("not recording a command: no chat for channel %s, or a roleplay", interaction.channel_id)
            return
        try:
            if not self.config.record_commands_in_roleplay and await self._is_roleplay(chat):
                return
            line = command_line(interaction, command)
            answer = cut(reply, REPLY_MAX_CHARS) if reply is not None else await reply_text(interaction, line)
            user = interaction.user
            await self._append(
                chat, {"id": str(user.id), "name": user.display_name, "is_owner": user.id == self.config.owner_user_id},
                [{"role": "user", "content": line}, {"role": "assistant", "content": answer}], "a command",
            )
        except ServiceUnavailable as exc:
            log.warning("a command was not recorded (%s)", exc)
        except Exception as exc:  # noqa: BLE001 - the command itself is done
            log.warning("a command was not recorded (%s)", type(exc).__name__)
