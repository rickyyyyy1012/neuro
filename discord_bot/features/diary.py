"""``/diary today | list | show <day>``: Neuro's diary, written and kept by the service (``core/features/diary.py``).

Owner only, all of it: an entry is made from the owner's private chats. (Discord does not allow a plain ``/diary``
next to subcommands, hence ``today``.)
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any

import discord
from discord import app_commands

from core.config import AppConfig

WRITE_TIMEOUT_S = 90.0  # the model call, with its retries
LIST_MAX_CHARS = 1900
OWNER_ONLY = "My diary is private. Only my owner gets to read it."
NO_OWNER = "The diary is locked until `owner_user_id` is set under [discord] in config.toml."
NOT_A_DAY = "That is not a date. Write it like 2026-01-31."
OLD_SERVICE = "The companion service doesn't know about my diary yet. Restart it."
ERROR_TEXT = {
    "disabled": "I'm not writing a diary at the moment (`[diary] enabled` is false). Old entries are still there.",
    "nothing_today": "Nothing happened today. Say something to me first, then I'll have something to write about.",
    "invalid_day": NOT_A_DAY,
    "not_found": "There is no entry for that day. `/diary list` shows the ones there are.",
    "GeminiRateLimitError": "Rate limited by Gemini. Try again in a bit.",
    "MissingAPIKeyError": "No Gemini key is set up yet.",
    "PromptBudgetExceeded": "Too much happened today, it doesn't fit in one prompt.",
}

Respond = Callable[[str], Awaitable[None]]


def error_text(code: str) -> str:
    return ERROR_TEXT.get(code, f"I couldn't write my diary ({code}). Try again in a moment.")


def entry_text(answer: dict[str, Any] | None) -> str:
    if answer is None:
        return OLD_SERVICE
    if "error" in answer:
        return error_text(str(answer["error"]))
    return f"**Neuro's diary, {answer['day']}**\n{answer['text']}"


def list_text(answer: dict[str, Any] | None) -> str:
    """The days, newest first; the oldest are left out if they do not fit in one message."""
    if answer is None:
        return OLD_SERVICE
    days = answer["days"]
    if not days:
        return "The diary is empty. `/diary today` writes the first entry."
    lines = ["**Neuro's diary**"]
    left = LIST_MAX_CHARS
    for shown, day in enumerate(days):
        left -= len(day) + 3
        if left < 0:
            lines.append(f"…and {len(days) - shown} older.")
            break
        lines.append(f"- {day}")
    return "\n".join(lines)


def setup(bot: Any, _get_config: Callable[[], AppConfig]) -> None:
    async def answer(interaction: discord.Interaction, build: Callable[[], Awaitable[str]]) -> None:
        async def run(respond: Respond) -> None:
            owner = bot.config.owner_user_id
            if not owner:
                await respond(NO_OWNER)
            elif interaction.user.id != owner:
                await respond(OWNER_ONLY)
            else:
                await respond(await build())

        await bot._answer(interaction, run)  # noqa: SLF001 - part of the feature interface

    group = app_commands.Group(name="diary", description="My diary (owner only)")

    @group.command(name="today", description="Read today's entry; I write it if there is none yet (owner only)")
    async def today(interaction: discord.Interaction) -> None:
        async def build() -> str:
            return entry_text(await bot.service.post_json("/diary/today", {}, timeout_s=WRITE_TIMEOUT_S))

        await answer(interaction, build)

    @group.command(name="list", description="Which days have an entry (owner only)")
    async def list_(interaction: discord.Interaction) -> None:
        async def build() -> str:
            return list_text(await bot.service.get_json("/diary/list"))

        await answer(interaction, build)

    @group.command(name="show", description="Read the entry of one day (owner only)")
    @app_commands.describe(day="The day, like 2026-01-31")
    async def show(interaction: discord.Interaction, day: str) -> None:
        async def build() -> str:
            try:
                wanted = date.fromisoformat(day.strip()).isoformat()  # it goes into the path of a request
            except ValueError:
                return NOT_A_DAY
            return entry_text(await bot.service.get_json(f"/diary/{wanted}"))

        await answer(interaction, build)

    bot.tree.add_command(group)
