"""Local times of other days.

``now`` in a tick, or from the context's clock, is ``datetime.now().astimezone()``. Its ``tzinfo`` is only the offset of today, so a
moment from before the clocks changed would be an hour off with it, and near midnight a day.
"""

from __future__ import annotations

from datetime import datetime, timezone, tzinfo


def zone_of(now: datetime) -> tzinfo | None:
    """What to give to ``astimezone`` for another moment on the clock of ``now``. None: the zone of this PC, by its rules for that day.

    Only if ``now`` has a bare offset, and that of this PC, which has a name too. A test's clock with an offset of its own keeps it.
    """
    here = now.astimezone()
    ours = isinstance(now.tzinfo, timezone) and (now.utcoffset(), now.tzname()) == (here.utcoffset(), here.tzname())
    return None if ours else now.tzinfo


def on_the_clock(wall: datetime, now: datetime) -> datetime:
    """The moment at which the clock of ``now`` shows ``wall``, a time without a zone."""
    zone = zone_of(now)
    return wall.astimezone() if zone is None else wall.replace(tzinfo=zone)
