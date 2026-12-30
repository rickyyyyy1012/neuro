"""When a nightly job tries again after a failed model call.

A PC that wakes up has no network for some seconds, and a pass that is due starts right away. So without a connection it is tried
again soon, at most ``OFFLINE_TRIES`` times in a row. After any other failure it waits an hour, then twice as long each time:
input that always fails must not cost requests every hour for ever.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
from pathlib import Path
import socket
from typing import Any

from core.features._clock import on_the_clock
from core.files import read_if_there
from core.history import parse_ts

SOON = timedelta(minutes=5)
OFFLINE_TRIES = 6
RETRY_AFTER = timedelta(hours=1)  # doubled with each failure
LONGEST = timedelta(hours=8)
MAX_BLOCKED = 3  # so often the filters may refuse all of it, before less is sent


def is_offline(exc: BaseException) -> bool:
    """Whether a model call failed because there was no connection. The provider wraps such an error, so it is in ``__cause__``.

    By name, because httpx is only there in the service's venv. A connection that broke during the answer does not count.
    """
    seen: set[int] = set()
    cause: BaseException | None = exc
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        names = {cls.__name__ for cls in type(cause).__mro__}
        if isinstance(cause, (ConnectionError, socket.gaierror)) or names & {"ConnectError", "ConnectTimeout"}:
            return True
        cause = cause.__cause__
    return False


def is_blocked(exc: BaseException) -> bool:
    """Whether Gemini's filters refused it. By name: core/features does not import the provider."""
    return type(exc).__name__ == "GeminiBlockedError"


def read_state(path: Path) -> dict[str, Any]:
    """A job's state file, ``{}`` if there is none or it is damaged. OSError if it cannot be read now: then the job has to wait, or it
    would begin again and write that over what is in there."""
    try:
        raw = json.loads(read_if_there(path) or "{}")
    except (ValueError, RecursionError):
        return {}
    return raw if isinstance(raw, dict) else {}


def latest_night(now: datetime, hour: int) -> datetime:
    """The last time that it was ``hour`` o'clock. A pass that did not come to it before midnight is still due after."""
    wall = now.replace(hour=min(23, max(0, hour)), minute=0, second=0, microsecond=0, tzinfo=None)
    tonight = on_the_clock(wall, now)
    return tonight if tonight <= now else on_the_clock(wall - timedelta(days=1), now)


@dataclass(slots=True)
class Backoff:
    """The failures since the last success."""

    longest: timedelta = LONGEST
    retry_after: timedelta = RETRY_AFTER
    failed_at: datetime | None = None
    retry_at: datetime | None = None
    failures: int = 0  # without those for want of a connection
    offline: int = 0

    def failed(self, exc: BaseException, now: datetime) -> None:
        if is_offline(exc):
            self.offline += 1
            pause = SOON if self.offline <= OFFLINE_TRIES else self.retry_after
        else:
            self.failures += 1
            pause = min(self.longest, self.retry_after * 2 ** min(self.failures - 1, 5))
        self.failed_at, self.retry_at = now, now + pause

    def succeeded(self) -> None:
        self.failed_at = self.retry_at = None
        self.failures = self.offline = 0

    def waiting(self, now: datetime) -> bool:
        """False too if the failure lies in the future: then the clock was wrong."""
        return self.failed_at is not None and self.retry_at is not None and self.failed_at <= now < self.retry_at

    def state(self) -> dict[str, Any]:
        """For the job's state file, so that a restart does not begin again."""
        if self.failed_at is None or self.retry_at is None:
            return {"failed_at": None}
        return {"failed_at": self.failed_at.isoformat(), "retry_at": self.retry_at.isoformat(), "failures": self.failures}

    @classmethod
    def load(cls, raw: Mapping[str, Any]) -> Backoff:
        """A damaged file, or one from before ``retry_at``, means an hour's pause after ``failed_at``."""
        made = cls(failed_at=parse_ts(raw.get("failed_at")))
        if made.failed_at is not None:
            failures = raw.get("failures")
            made.failures = failures if type(failures) is int and 0 <= failures < 1000 else 1
            made.retry_at = parse_ts(raw.get("retry_at")) or made.failed_at + RETRY_AFTER
        return made
