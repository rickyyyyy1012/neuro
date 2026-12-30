"""Local times of other days.

``now`` in a tick, or from the context's clock, is ``datetime.now().astimezone()``. Its ``tzinfo`` is only the offset of today, so a
moment from before the clocks changed would be an hour off with it, and near midnight a day.
"""

from __future__ import annotations

from datetime import datetime

from core.history import zone_of


def on_the_clock(wall: datetime, now: datetime) -> datetime:
    """The moment at which the clock of ``now`` shows ``wall``, a time without a zone."""
    zone = zone_of(now)
    return wall.astimezone() if zone is None else wall.replace(tzinfo=zone)
