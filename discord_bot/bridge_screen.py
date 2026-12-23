"""The part of ``Bridge`` that shows Neuro the owner's screen: ``/screenshot``, ``/watch`` and the trigger phrases."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
from typing import Any
import uuid

from discord_bot.config import DiscordConfig
from discord_bot.messages import SERVICE_DOWN
from discord_bot.screen import ScreenCaptureError, capture_primary_png
from discord_bot.watch import ScreenWatch

log = logging.getLogger("discord_bot")

SCREENSHOT_TEXT = "Look at my screen."  # what /screenshot says when no text is given
SCREENSHOT_FAILED = "I couldn't take a screenshot. The bot's log says why."
SCREENSHOT_OWNER_ONLY = "Only my owner can show me the screen."
SCREENSHOT_NO_OWNER = "Screenshots are off until `owner_user_id` is set under [discord] in config.toml."
NOT_WHEN_HOSTED = "Not available in hosted mode."
SCREENSHOT_FAILED_NOTE = "[the screenshot could not be taken]"  # goes to the model instead of the image


async def take_screenshot() -> tuple[bytes, str] | None:
    """The owner's primary screen, or None (logged) if it cannot be captured."""
    try:
        return await asyncio.to_thread(capture_primary_png), "image/png"
    except ScreenCaptureError as exc:
        log.error("could not capture the screen (%s)", exc)
        return None


class ScreenTurns:
    """A base class of ``Bridge``, which has what is declared here."""

    config: DiscordConfig
    watch: ScreenWatch
    _watch_request: str | None
    _send_turn: Callable[..., Awaitable[bool]]
    _speaker: Callable[[Any], dict[str, Any]]

    def _asks_for_screen(self, user_id: int, text: str) -> bool:
        """Whether the owner said one of the ``screen_trigger_phrases``. It is their screen: owner only."""
        if user_id != self.config.owner_user_id or not self.config.triggers_screenshot(text):
            return False
        if self.config.hosted:
            log.info("no screenshot for a trigger phrase: not available in hosted mode")
            return False
        return True

    async def _refuses_screen(self, user: Any, respond: Any) -> bool:
        """The screen is the owner's: tell anyone else so, and return True. A host has no screen at all."""
        if self.config.hosted:
            await respond(NOT_WHEN_HOSTED)
            return True
        if user.id == self.config.owner_user_id:
            return False
        await respond(SCREENSHOT_OWNER_ONLY if self.config.owner_user_id else SCREENSHOT_NO_OWNER)
        return True

    async def screenshot(self, user: Any, channel: Any, text: str | None, respond: Any) -> None:
        """``/screenshot``: a chat turn with a fresh capture of the owner's screen. Owner only."""
        if await self._refuses_screen(user, respond):
            return
        text = (text or "").strip() or SCREENSHOT_TEXT
        image = await take_screenshot()
        if image is None:
            await respond(SCREENSHOT_FAILED)
        elif await self._send_turn(text, channel, self._speaker(user), image=image):
            await respond(f"[screenshot] {text}")
        else:
            await respond(SERVICE_DOWN)

    async def watch_on(self, user: Any, channel: Any, respond: Any) -> None:
        """``/watch on``: from now on a screenshot turn in this channel every ``[watch] interval_s``. Owner only."""
        if await self._refuses_screen(user, respond):
            return
        await self.watch.start(channel.id, lambda: self._watch_tick(channel, self._speaker(user)))
        await respond(f"Watching every {self.watch.interval_s:g}s, max {self.watch.max_per_hour}/hour.")

    async def watch_off(self, user: Any, respond: Any) -> None:
        if await self._refuses_screen(user, respond):
            return
        await respond("Stopped watching." if await self.watch.stop() else "not watching")

    async def watch_status_text(self) -> str:
        return NOT_WHEN_HOSTED if self.config.hosted else self.watch.status_text()

    async def _watch_tick(self, channel: Any, speaker: dict[str, Any]) -> bool:
        image = await take_screenshot()
        if image is None:
            return False
        self._watch_request = uuid.uuid4().hex
        sent = await self._send_turn(SCREENSHOT_TEXT, channel, speaker, request_id=self._watch_request, image=image,
                                     source="watch")
        if not sent:
            log.warning("skipped a watch capture: the companion service is not reachable")
        return sent
