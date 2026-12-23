"""``/say <text>``: the text in Neuro's voice, as an MP3 in the channel. The service makes the audio."""

from __future__ import annotations

from collections.abc import Callable
import io
import logging
from typing import Any

import discord
from discord import app_commands

from core.config import AppConfig

log = logging.getLogger("discord_bot.features")

FILE_NAME = "say.mp3"
CAPTION_MAX_CHARS = 80  # of the text
OWNER_ONLY = "Only my owner can use /say."
NO_OWNER = "/say is off until `owner_user_id` is set under [discord] in config.toml."
UPLOAD_FAILED = "I made the audio, but Discord didn't take the file."


def caption(text: str) -> str:
    return "🔊 " + " ".join(text.split())[:CAPTION_MAX_CHARS].rstrip()


def setup(bot: Any, _get_config: Callable[[], AppConfig]) -> None:
    async def run(user_id: int, text: str, respond: Any) -> None:
        owner_id = bot.config.owner_user_id
        if not owner_id or user_id != owner_id:
            await respond(OWNER_ONLY if owner_id else NO_OWNER)
            return
        audio, refusal = await bot.service.post_for_audio("/tts/say", {"text": text})
        if not audio:
            await respond(refusal)
            return
        try:
            await respond(caption(text), file=discord.File(io.BytesIO(audio), FILE_NAME))
        except discord.HTTPException as exc:
            log.warning("/say: Discord refused the file (HTTP %s)", exc.status)
            await respond(UPLOAD_FAILED)

    @bot.tree.command(name="say", description="Say something in my voice, as an audio file (owner only)")
    @app_commands.describe(text="What I should say")
    async def say(interaction: discord.Interaction, text: str) -> None:
        await bot._answer(interaction, lambda respond: run(interaction.user.id, text, respond))  # noqa: SLF001
