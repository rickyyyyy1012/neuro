"""``/mood`` for everybody, and ``/note add | list | remove``: the owner's notes on how Neuro should behave.

Neither asks the model. The notes are kept by ``core/features/persona_notes.py``; the brain reads them.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
import logging
import math
from pathlib import Path
from typing import Any

import discord
from discord import app_commands

from core.config import AppConfig
from core.features.persona_notes import (
    MAX_NOTES, NOTE_MAX_CHARS, NOTES_NAME, NoteError, add_note, load_notes, remove_note,
)
from core.history import one_line

log = logging.getLogger("discord_bot.misc_cmds")

LIST_MAX_CHARS = 1900
NO_MOOD = "I can't tell what mood I'm in right now."
OWNER_ONLY = "Only my owner gets to leave me notes."
NO_OWNER = "Notes are locked until `owner_user_id` is set under [discord] in config.toml."
NO_NOTES = "There are no notes yet. `/note add` writes the first one."
UNREADABLE = f"I can't read `{NOTES_NAME}` right now."
NOT_SAVED = "I couldn't save that note, try again."
NOT_REMOVED = "I couldn't remove that note, try again."

Respond = Callable[[str], Awaitable[None]]


def _dial(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return f"{value:.2f}"


def _changed(value: Any) -> str:
    """When, as a Discord timestamp; "" if it is missing or no date."""
    try:
        moment = datetime.fromisoformat(value)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return f"<t:{int(moment.timestamp())}:R>"
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def mood_text(status: Any) -> str:
    """``status`` is the answer of ``GET /status``."""
    mood = status.get("mood") if isinstance(status, dict) else None
    if not isinstance(mood, dict):
        return NO_MOOD
    dials = [f"{name} {shown}" for name in ("energy", "mischief") if (shown := _dial(mood.get(name))) is not None]
    if not dials:
        return NO_MOOD
    changed = _changed(mood.get("updated_at"))
    return f"mood: {' · '.join(dials)}" + (f" (last changed {changed})" if changed else "")


def list_text(notes: list[str]) -> str:
    """All notes, numbered. If they do not fit in one message, the long ones are cut."""
    if not notes:
        return NO_NOTES
    limit = max(len(note) for note in notes)
    if sum(len(note) + 5 for note in notes) > LIST_MAX_CHARS:  # 5: "12. " and the line break
        limit = LIST_MAX_CHARS // len(notes) - 5
    return "\n".join(f"{number}. {one_line(note, limit)}" for number, note in enumerate(notes, 1))


def setup(bot: Any, get_config: Callable[[], AppConfig]) -> None:
    memory_dir = Path(get_config().paths.memory_dir)

    @bot.tree.command(name="mood", description="What mood I'm in")
    async def mood(interaction: discord.Interaction) -> None:
        async def run(respond: Respond) -> None:
            await respond(mood_text(await bot.service.get_json("/status")))

        await bot._answer(interaction, run)  # noqa: SLF001 - part of the feature interface

    async def for_owner(interaction: discord.Interaction, build: Callable[[], str]) -> None:
        async def run(respond: Respond) -> None:
            owner = bot.config.owner_user_id
            if not owner:
                await respond(NO_OWNER)
            elif interaction.user.id != owner:
                await respond(OWNER_ONLY)
            else:
                await respond(build())

        await bot._answer(interaction, run)  # noqa: SLF001

    group = app_commands.Group(name="note", description="Notes on how I should behave (owner only)")

    @group.command(name="add", description="Leave me a note on how to behave (owner only)")
    @app_commands.describe(text=f"One line, {NOTE_MAX_CHARS} characters at most")
    async def add(interaction: discord.Interaction, text: str) -> None:
        def build() -> str:
            try:
                count, dropped = add_note(memory_dir, text)
            except NoteError as exc:
                return str(exc)
            except OSError as exc:
                log.error("a note could not be saved (%s)", type(exc).__name__)
                return NOT_SAVED
            return f"Noted ({count} of {MAX_NOTES})." + (" The oldest note made room for it." if dropped else "")

        await for_owner(interaction, build)

    @group.command(name="list", description="The notes you left me (owner only)")
    async def list_(interaction: discord.Interaction) -> None:
        def build() -> str:
            try:
                return list_text(load_notes(memory_dir))
            except (OSError, UnicodeError) as exc:
                log.error("the notes could not be read (%s)", type(exc).__name__)
                return UNREADABLE

        await for_owner(interaction, build)

    @group.command(name="remove", description="Remove a note you left me (owner only)")
    @app_commands.describe(number="Its number in /note list")
    async def remove(interaction: discord.Interaction, number: int) -> None:
        def build() -> str:
            try:
                note, left = remove_note(memory_dir, number)
            except NoteError as exc:
                return str(exc)
            except OSError as exc:
                log.error("a note could not be removed (%s)", type(exc).__name__)
                return NOT_REMOVED
            return f"Removed: {one_line(note, NOTE_MAX_CHARS)} ({left} left)"

        await for_owner(interaction, build)

    bot.tree.add_command(group)
