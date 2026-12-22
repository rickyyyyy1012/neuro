"""``/watch``: a screenshot for Neuro every ``[watch] interval_s``. Off by default, and forgotten on a restart."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
import time
from typing import Any

from core.config import WatchSection

log = logging.getLogger("discord_bot.watch")

HOUR_S = 3600.0
MIN_INTERVAL_S = 10.0  # a typo in config.toml must not capture the screen nonstop


class ScreenWatch:
    """Calls ``capture`` (which returns whether it worked) on a timer, at most ``max_per_hour`` times an hour."""

    def __init__(
        self,
        config: WatchSection,
        *,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.interval_s = max(MIN_INTERVAL_S, config.interval_s)
        self.max_per_hour = config.max_per_hour
        self._sleep, self._clock = sleep, clock
        self.watch_task: asyncio.Task[None] | None = None
        self.watch_channel_id: int | None = None
        self.watch_since = 0.0
        # Kept when the watch is turned off, so that turning it on again does not get around the cap.
        self.watch_count_hour = 0
        self.watch_hour_start = 0.0

    @property
    def running(self) -> bool:
        return self.watch_task is not None and not self.watch_task.done()

    async def start(self, channel_id: int, capture: Callable[[], Awaitable[bool]]) -> None:
        """Start watching; a watch that is already running is replaced (it may be for another channel)."""
        await self.stop()
        self.watch_channel_id, self.watch_since = channel_id, self._clock()
        self.watch_task = asyncio.create_task(self._loop(capture))

    async def stop(self) -> bool:
        """Returns whether there was a watch to stop."""
        was_running, task = self.running, self.watch_task
        self.watch_task = self.watch_channel_id = None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return was_running

    def _roll_hour(self) -> None:
        now = self._clock()
        if now - self.watch_hour_start >= HOUR_S:
            self.watch_hour_start, self.watch_count_hour = now, 0

    async def _loop(self, capture: Callable[[], Awaitable[bool]]) -> None:
        while True:
            await self._sleep(self.interval_s)
            self._roll_hour()
            if self.watch_count_hour >= self.max_per_hour:
                continue
            try:
                if await capture():
                    self.watch_count_hour += 1
            except Exception as exc:  # noqa: BLE001 - one bad tick must not end the watch
                log.error("a watch capture failed (%s)", type(exc).__name__)

    def status_text(self) -> str:
        if not self.running:
            return "not watching"
        self._roll_hour()
        since = time.strftime("%H:%M", time.localtime(self.watch_since))
        count = self.watch_count_hour
        return f"watching since {since}, {count} capture{'' if count == 1 else 's'} this hour"
