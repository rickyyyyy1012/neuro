"""``/remind in``, ``/reminders`` and ``/unremind``: a ping later, in the channel where it was asked for.

A private reminder comes as a direct message, and its text is never shown in a channel. If Discord refuses the message
(the user does not allow them), the user is told once in the channel how to allow it, without the text. The reminder
is kept and tried again after each of ``DM_RETRY_DELAYS``, about a day in all, and only then dropped. A repeating one is never dropped.

``/remind in`` takes a rhythm as its time ("every weekday 8:30"). What was missed while the bot was off comes once, and says that it is late.

Neuro can set one too (``core/tools.py``, in the service). It comes through the inbox of ``core/features/reminders.py``, which is
emptied here. One that was set at the PC has no channel and goes to the main one. So does one whose channel is gone or closed to the bot.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
import logging
from pathlib import Path
from typing import Any

import discord
from discord import app_commands

from core.config import AppConfig
from core.features.reminders import STORE_NAME, Reminder, ReminderError, ReminderStore
from core.history import one_line
from discord_bot.messages import SEND_TIMEOUT_S, send

log = logging.getLogger("discord_bot.reminders")

CHECK_INTERVAL_S = 20.0
PREVIEW_CHARS = 80
WHEN = "10m, 18:30, tomorrow 9:00, friday 18:00, every weekday 8:30, every 2 hours, every month on the 1st"  # 100 at most
HERE_INSTEAD = "\n-# I can't post in the channel where you asked for it."
SERIES_ENDS = "\n-# The channel where you asked for it is gone, so it doesn't come again."
DAMAGED = ("Some of your reminders could not be read, so they won't come. `/reminders` shows what is left. The damaged file is still "
           "there: `{name}` in the memory folder.")
LATE = timedelta(minutes=5)  # the bot was off: say when it was due
LIST_MAX_CHARS = 1900  # of the 2000 in a message; the rest is for "... and 12 more"
DM_RETRY_DELAYS = tuple(timedelta(minutes=m) for m in (10, 30, 120, 360, 900))
PRIVATE_TEXT = "(private)"
DM_REFUSED = (
    "I couldn't send you a private reminder: Discord doesn't let me message you directly. Allow direct messages from "
    "members in this server's privacy settings. I'll keep trying"
)


def when(moment: datetime) -> str:
    """Discord shows this in the reader's own time zone, and keeps "in 5 minutes" up to date."""
    unix = int(moment.timestamp())
    return f"<t:{unix}:f> (<t:{unix}:R>)"


def list_text(reminders: list[Reminder]) -> str:
    if not reminders:
        return "You have no reminders."
    lines: list[str] = []
    size = 0
    for reminder in reminders:
        text = PRIVATE_TEXT if reminder.private else one_line(reminder.text, PREVIEW_CHARS)
        rhythm = f", {reminder.repeat}" if reminder.repeat else ""
        line = f"`{reminder.id}` {when(reminder.due)}{rhythm}: {text}"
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
        posted: Callable[[int, int, str], Awaitable[None]] | None = None, damaged_file: str = "",
    ) -> None:
        """``posted`` hears of every reminder that was posted in a channel: the channel, the user and the text. Never of a private one.

        ``damaged_file`` is what the store has just set aside. The owner hears of it once, in the main channel."""
        self._damaged_file = damaged_file
        self.bot, self.store, self.main_channel_id, self._sleep, self._posted = bot, store, main_channel_id, sleep, posted

    async def run(self) -> None:
        while True:
            await self._say_damaged()
            await self.check()
            await self._sleep(CHECK_INTERVAL_S)

    async def _say_damaged(self) -> None:
        if not self._damaged_file or not self.main_channel_id:
            return
        try:
            channel = self.bot.get_channel(self.main_channel_id) or await self.bot.fetch_channel(self.main_channel_id)
        except Exception as exc:  # noqa: BLE001 - the reminders that are left must still come
            log.warning("could not say that reminders are damaged (%s)", type(exc).__name__)
            return
        name, self._damaged_file = self._damaged_file, ""
        await send(channel, DAMAGED.format(name=name))

    async def check(self) -> None:
        """Post what is due. A reminder is done with once it was posted, or if nobody can be reached with it for good."""
        self.store.flush()
        self.store.take_inbox(self.main_channel_id)
        for reminder_id in [reminder.id for reminder in self.store.due()]:
            if (reminder := self.store.begin(reminder_id)) is None:
                continue  # cancelled while another one was posted
            posted_in: int | None = None
            try:
                if reminder.private:
                    if not await self._post_private(reminder):
                        continue
                else:
                    posted_in = await self._post(reminder)
            except (discord.NotFound, discord.Forbidden) as exc:
                log.warning("reminder %d dropped: its channel is gone or closed to me (%s)",
                            reminder.id, type(exc).__name__)
                if isinstance(exc, discord.NotFound):  # one that is closed may open again before a repeating one comes next
                    self.store.remove(reminder.id, reminder.user_id)
            except discord.HTTPException as exc:
                if exc.status == 429 or exc.status >= 500:
                    log.warning("reminder %d not posted (%s), trying again", reminder.id, type(exc).__name__)
                    continue
                log.error("reminder %d dropped: Discord refuses it (HTTP %s)", reminder.id, exc.status)  # it would for ever
            except Exception as exc:  # noqa: BLE001 - it must not stop the others, nor the loop
                log.warning("reminder %d not posted (%s), trying again", reminder.id, type(exc).__name__)
                continue
            self.store.done(reminder.id)
            if posted_in is not None and self._posted is not None:
                await self._posted(posted_in, reminder.user_id, reminder.text)

    def _late(self, reminder: Reminder) -> str:
        """For one that comes late because the bot was off, or Discord was away. Not one whose time was moved."""
        due = reminder.owed or reminder.due
        late = not reminder.dm_refusals and self.store.now() - due > LATE
        return f"\n-# It was due {when(due)}, but I was offline." if late else ""

    @staticmethod
    def _nonce(reminder: Reminder) -> str:
        """Discord takes a message with the same one only once within some minutes: for a post whose answer or whose note got lost."""
        return f"r{reminder.id}-{int((reminder.owed or reminder.due).timestamp())}"

    async def _post(self, reminder: Reminder) -> int:
        """Post it, in the main channel if its own refuses it for good. Returns the channel's id."""
        text, nonce = f"reminder: {reminder.text}{self._late(reminder)}", self._nonce(reminder)
        try:
            await self._ping(reminder, reminder.channel_id, text, nonce=nonce)
            return reminder.channel_id
        except discord.HTTPException as exc:
            if not self._main_instead(reminder, exc):
                raise
            series_ends = reminder.repeat is not None and isinstance(exc, discord.NotFound)
        await self._ping(reminder, self.main_channel_id, text + (SERIES_ENDS if series_ends else HERE_INSTEAD), nonce=nonce)
        if series_ends:
            self.store.remove(reminder.id, reminder.user_id)
        return self.main_channel_id

    def _main_instead(self, reminder: Reminder, exc: discord.HTTPException) -> bool:
        """Whether the main channel is worth a try after this answer from the reminder's own."""
        for_good = exc.status != 429 and exc.status < 500
        if for_good and self.main_channel_id not in (0, reminder.channel_id):
            log.warning("reminder %d goes to the main channel: its own refuses it (HTTP %s)", reminder.id, exc.status)
            return True
        return False

    async def _ping(self, reminder: Reminder, channel_id: int, text: str, **options: Any) -> None:
        async with asyncio.timeout(SEND_TIMEOUT_S):
            await self._send(reminder, channel_id, text, **options)

    async def _send(self, reminder: Reminder, channel_id: int, text: str, **options: Any) -> None:
        channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
        # The text may contain other mentions, or @everyone: only the user who asked for it is pinged.
        only_them = discord.AllowedMentions(
            everyone=False, roles=False, users=[discord.Object(reminder.user_id)], replied_user=False
        )
        # No link previews: Neuro may have set it, with an address that something she read talked her into.
        await channel.send(f"⏰ <@{reminder.user_id}> {text}", allowed_mentions=only_them, suppress_embeds=True, **options)

    async def _post_private(self, reminder: Reminder) -> bool:
        """True if it is done with: sent, or refused too often. Other errors are raised, and tried again soon."""
        try:
            async with asyncio.timeout(SEND_TIMEOUT_S):
                user = self.bot.get_user(reminder.user_id) or await self.bot.fetch_user(reminder.user_id)
                await user.send(f"⏰ Reminder: {reminder.text}{self._late(reminder)}", nonce=self._nonce(reminder), suppress_embeds=True)
            return True
        except (discord.NotFound, discord.Forbidden) as exc:
            log.warning("the direct message of reminder %d was refused (%s)", reminder.id, type(exc).__name__)
        if reminder.dm_refusals >= len(DM_RETRY_DELAYS) and not reminder.repeat:
            log.warning("reminder %d dropped: its direct message was refused too often", reminder.id)
            return True
        if reminder.dm_refusals == 0:
            refused = DM_REFUSED + ("." if reminder.repeat else " for about a day, then I drop it.")
            try:
                try:
                    await self._ping(reminder, reminder.channel_id, refused)
                except (discord.NotFound, discord.Forbidden) as exc:
                    if not self._main_instead(reminder, exc):
                        raise
                    await self._ping(reminder, self.main_channel_id, refused)
            except (discord.NotFound, discord.Forbidden) as exc:
                log.warning("reminder %d: could not say so in its channel either (%s)", reminder.id, type(exc).__name__)
        self.store.refused(reminder.id, DM_RETRY_DELAYS[min(reminder.dm_refusals, len(DM_RETRY_DELAYS) - 1)])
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
            again = f" It comes {reminder.repeat}, until you cancel it with `/unremind {reminder.id}`." if reminder.repeat else ""
            await respond(f"Reminder `{reminder.id}` is set for {when(reminder.due)}.{again}{how}")

    async def show(self, user_id: int, respond: Any) -> None:
        self.store.take_inbox(self.main_channel_id)  # one that Neuro set a second ago is in the list
        await respond(list_text(self.store.for_user(user_id)))

    async def cancel(self, user_id: int, reminder_id: int, respond: Any) -> None:
        # The same answer for somebody else's id and for one that does not exist.
        removed = self.store.remove(reminder_id, user_id)
        await respond(f"Reminder `{reminder_id}` is cancelled." if removed
                      else f"You have no reminder `{reminder_id}`. `/reminders` lists yours.")


def _set_aside(path: Path) -> set[str]:
    """The copies that the store made of a damaged file."""
    return {file.name for file in path.parent.glob(f"{path.stem}.corrupt-*.json")}


def setup(bot: Any, get_config: Callable[[], AppConfig]) -> None:
    config = get_config()
    path = Path(config.paths.memory_dir) / STORE_NAME
    before = _set_aside(path)
    store = ReminderStore(path, config.reminders.max_per_user)
    reminders = Reminders(bot, store, main_channel_id=bot.config.chat_channel_id, posted=bot.command_log.reminded,
                          damaged_file=max(_set_aside(path) - before, default=""))
    register(bot, reminders, dm_option=config.reminders.dm_option)


def register(bot: Any, reminders: Reminders, *, dm_option: bool) -> None:
    remind = app_commands.Group(name="remind", description="Have me remind you of something")

    options = {"duration": WHEN, "text": "What to remind you of"}

    async def add(interaction: discord.Interaction, duration: str, text: str, private: bool) -> None:
        await bot._answer(interaction, lambda respond: reminders.add(
            interaction.user.id, interaction.channel_id, duration, text, respond, private=private))

    if dm_option:
        @remind.command(name="in", description="Remind you once or again and again, here or in a direct message")
        @app_commands.describe(**options, private="Send it as a direct message")
        async def remind_in(interaction: discord.Interaction, duration: str, text: str, private: bool = False) -> None:
            await add(interaction, duration, text, private)
    else:
        @remind.command(name="in", description="Remind you here, once or again and again")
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
