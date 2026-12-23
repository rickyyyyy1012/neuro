"""``/personality <name>``: how Neuro talks to the owner. No model call, and it works without the service.

The personalities and the file that says which one is on are in ``core/personality.py``; the brain reads it on every turn. The
command stays out of the chat history: a switch changes how she talks, not what she remembers.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
from pathlib import Path
from typing import Any

import discord
from discord import app_commands

from core.config import AppConfig
from core.personality import PERSONALITIES, select
from discord_bot.command_log import UNRECORDED_KEY

log = logging.getLogger("discord_bot.personality")

OWNER_ONLY = "Only my owner gets to change how I talk."
NO_OWNER = "This is locked until `owner_user_id` is set under [discord] in config.toml."
UNKNOWN = "I don't know that one. Pick one of: " + ", ".join(f"`{name}`" for name in PERSONALITIES)
NOT_SAVED = "I couldn't switch, try again."


def setup(bot: Any, get_config: Callable[[], AppConfig]) -> None:
    memory_dir = Path(get_config().paths.memory_dir)

    @bot.tree.command(name="personality", description="Change how I talk to you (owner only)")
    @app_commands.describe(name="Who I should be; I remember everything either way")
    @app_commands.choices(name=[app_commands.Choice(name=name, value=name) for name in PERSONALITIES])
    async def personality(interaction: discord.Interaction, name: str) -> None:
        interaction.extras[UNRECORDED_KEY] = True

        async def run(respond: Callable[[str], Awaitable[None]]) -> None:
            owner = bot.config.owner_user_id
            if not owner:
                await respond(NO_OWNER)
            elif interaction.user.id != owner:
                await respond(OWNER_ONLY)
            elif name not in PERSONALITIES:
                await respond(UNKNOWN)
            else:
                try:
                    switched = await asyncio.to_thread(select, memory_dir, name)
                except OSError as exc:
                    log.error("the personality could not be saved (%s)", type(exc).__name__)
                    await respond(NOT_SAVED)
                    return
                await respond(PERSONALITIES[name].switched if switched else f"I'm already on `{name}`.")

        await bot._answer(interaction, run)  # noqa: SLF001 - part of the feature interface
