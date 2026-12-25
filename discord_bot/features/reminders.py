"""``/remind in``, ``/reminders`` and ``/unremind``: a ping later, in the channel where it was asked for.

A private reminder comes as a direct message, and its text is never shown in a channel. If Discord refuses the message
(the user does not allow them), the user is told once in the channel how to allow it, without the text. The reminder
is kept and tried again after each of ``DM_RETRY_DELAYS``, about a day in all, and only then dropped.

Neuro can set one too (``core/tools.py``, in the service). It comes through the inbox of ``core/features/reminders.py``, which is
emptied here. One that was set at the PC has no channel and goes to the main one.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
import logging
from pathlib import Path
from typing import Any

import discord
from discord import app_commands

from core.config import AppConfig
from core.features.reminders import STORE_NAME, TIMES, Reminder, ReminderError, ReminderStore
from core.history import one_line

log = logging.getLogger("discord_bot.reminders")

CHECK_INTERVAL_S = 20.0
PREVIEW_CHARS = 80
LATE = timedelta(minutes=5)  # the bot was off: say when it was due
LIST_MAX_CHARS = 1900  # of the 2000 in a message; the rest is for "... and 12 more"
DM_RETRY_DELAYS = tuple(timedelta(minutes=m) for m in (10, 30, 120, 360, 900))
PRIVATE_TEXT = "(private)"
DM_REFUSED = (
    "I couldn't send you a private reminder: Discord doesn't let me message you directly. Allow direct messages from "
    "members in this server's privacy settings. I'll keep trying for about a day, then I drop it."
)


def when(reminder: Reminder) -> str:
    """Discord shows this in the reader's own time zone, and keeps "in 5 minutes" up to date."""
    unix = int(reminder.due.timestamp())
    return f"<t:{unix}:f> (<t:{unix}:R>)"


def list_text(reminders: list[Reminder]) -> str:
    if not reminders:
        return "You have no reminders."
    lines: list[str] = []
    size = 0
    for reminder in reminders:
        text = PRIVATE_TEXT if reminder.private else one_line(reminder.text, PREVIEW_CHARS)
        line = f"`{reminder.id}` {when(reminder)}: {text}"
        size += len(line) + 1
        if size > LIST_MAX_CHARS:
            lines.append(f"... and {len(reminders) - len(lines)} more")
            break
        lines.append(line)
    return "\n".join(lines)


class Reminders:
    def __init__(
        self, bot: Any, store: ReminderStore, *, main_channel_id: int = 0,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self.bot, self.store, self.main_channel_id, self._sleep = bot, store, main_channel_id, sleep

    async def run(self) -> None:
        while True:
            await self.check()
            await self._sleep(CHECK_INTERVAL_S)

    async def check(self) -> None:
        """Post what is due. A reminder is removed once it was posted, or if nobody can be reached with it for good."""
        self.store.flush()
        self.store.take_inbox(self.main_channel_id)
        for reminder in self.store.due():
            try:
                if reminder.private:
                    if not await self._post_private(reminder):
                        continue
                else:
                    await self._post(reminder)
            except (discord.NotFound, discord.Forbidden) as exc:
                log.warning("reminder %d dropped: its channel is gone or closed to me (%s)",
                            reminder.id, type(exc).__name__)
            except Exception as exc:  # noqa: BLE001 - it must not stop the others, nor the loop
                log.warning("reminder %d not posted (%s), trying again", reminder.id, type(exc).__name__)
                continue
            self.store.remove(reminder.id, reminder.user_id)

    def _late(self, reminder: Reminder) -> str:
        """For one that comes late because the bot was off, or Discord was away. Not one whose time was moved."""
        late = not reminder.dm_refusals and self.store.now() - reminder.due > LATE
        return f"\n-# It was due {when(reminder)}, but I was offline." if late else ""

    async def _post(self, reminder: Reminder) -> None:
        await self._ping(reminder, f"reminder: {reminder.text}{self._late(reminder)}")

    async def _ping(self, reminder: Reminder, text: str) -> None:
        channel = self.bot.get_channel(reminder.channel_id) or await self.bot.fetch_channel(reminder.channel_id)
        # The text may contain other mentions, or @everyone: only the user who asked for it is pinged.
        only_them = discord.AllowedMentions(
            everyone=False, roles=False, users=[discord.Object(reminder.user_id)], replied_user=False
        )
        await channel.send(f"⏰ <@{reminder.user_id}> {text}", allowed_mentions=only_them)

    async def _post_private(self, reminder: Reminder) -> bool:
        """True if it is done with: sent, or refused too often. Other errors are raised, and tried again soon."""
        try:
            user = self.bot.get_user(reminder.user_id) or await self.bot.fetch_user(reminder.user_id)
            await user.send(f"⏰ Reminder: {reminder.text}{self._late(reminder)}")
            return True
        except (discord.NotFound, discord.Forbidden) as exc:
            log.warning("the direct message of reminder %d was refused (%s)", reminder.id, type(exc).__name__)
        if reminder.dm_refusals >= len(DM_RETRY_DELAYS):
            log.warning("reminder %d dropped: its direct message was refused too often", reminder.id)
            return True
        if reminder.dm_refusals == 0:
            try:
                await self._ping(reminder, DM_REFUSED)
            except (discord.NotFound, discord.Forbidden) as exc:
                log.warning("reminder %d: could not say so in its channel either (%s)", reminder.id, type(exc).__name__)
        self.store.refused(reminder.id, DM_RETRY_DELAYS[reminder.dm_refusals])
        return False

    async def add(
        self, user_id: int, channel_id: int, duration: str, text: str, respond: Any, *, private: bool = False
    ) -> None:
        self.store.take_inbox(self.main_channel_id)  # they count too
        try:
            reminder = self.store.add(user_id, channel_id, duration, text, private=private)
        except ReminderError as exc:
            await respond(str(exc))
        except OSError as exc:
            log.error("a reminder could not be saved (%s)", type(exc).__name__)
            await respond("I couldn't save that reminder, try again.")
        else:
            how = " It will come as a direct message." if private else ""
            await respond(f"Reminder `{reminder.id}` is set for {when(reminder)}.{how}")

    async def show(self, user_id: int, respond: Any) -> None:
        self.store.take_inbox(self.main_channel_id)  # one that Neuro set a second ago is in the list
        await respond(list_text(self.store.for_user(user_id)))

    async def cancel(self, user_id: int, reminder_id: int, respond: Any) -> None:
        # The same answer for somebody else's id and for one that does not exist.
        removed = self.store.remove(reminder_id, user_id)
        await respond(f"Reminder `{reminder_id}` is cancelled." if removed
                      else f"You have no reminder `{reminder_id}`. `/reminders` lists yours.")


def setup(bot: Any, get_config: Callable[[], AppConfig]) -> None:
    config = get_config()
    store = ReminderStore(Path(config.paths.memory_dir) / STORE_NAME, config.reminders.max_per_user)
    register(bot, Reminders(bot, store, main_channel_id=bot.config.chat_channel_id), dm_option=config.reminders.dm_option)


def register(bot: Any, reminders: Reminders, *, dm_option: bool) -> None:
    remind = app_commands.Group(name="remind", description="Have me remind you of something")

    options = {"duration": f"When: {TIMES}", "text": "What to remind you of"}

    async def add(interaction: discord.Interaction, duration: str, text: str, private: bool) -> None:
        await bot._answer(interaction, lambda respond: reminders.add(
            interaction.user.id, interaction.channel_id, duration, text, respond, private=private))

    if dm_option:
        @remind.command(name="in", description="Remind you after some time, here or in a direct message")
        @app_commands.describe(**options, private="Send it as a direct message")
        async def remind_in(interaction: discord.Interaction, duration: str, text: str, private: bool = False) -> None:
            await add(interaction, duration, text, private)
    else:
        @remind.command(name="in", description="Remind you here after some time")
        @app_commands.describe(**options)
        async def remind_in_channel(interaction: discord.Interaction, duration: str, text: str) -> None:
            await add(interaction, duration, text, False)

    @bot.tree.command(name="reminders", description="List your reminders")
    async def reminders_(interaction: discord.Interaction) -> None:
        await bot._answer(interaction, lambda respond: reminders.show(interaction.user.id, respond))

    @bot.tree.command(name="unremind", description="Cancel one of your reminders")
    @app_commands.describe(reminder_id="The number from /reminders")
    @app_commands.rename(reminder_id="id")
    async def unremind(interaction: discord.Interaction, reminder_id: int) -> None:
        await bot._answer(interaction, lambda respond: reminders.cancel(interaction.user.id, reminder_id, respond))

    bot.tree.add_command(remind)
    bot.add_loop(reminders.run)
