"""Older moments in the prompt have the time that the PC's clock had then, also from before summer or winter time began."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
import time
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from core.brain import CompanionBrain, build_contents
from core.config import AppConfig
from core.history import ChatHistory, zone_of
from tests.test_brain import _FakeModel

pytestmark = pytest.mark.skipif(not hasattr(time, "tzset"), reason="Windows cannot change the zone of one process")
WINTER = datetime(2026, 12, 30, 11, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def berlin(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A PC in Berlin: one hour before UTC in winter, two in summer."""
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_a_pause_that_began_in_summer() -> None:
    now = WINTER.astimezone()
    assert now.utcoffset() == timedelta(hours=1) and now.tzinfo != ZoneInfo("Europe/Berlin")  # what the brain's clock gives
    said = [{"role": "user", "content": "off to bed", "ts": "2026-07-01T22:30:00+00:00"}]
    texts = [content["parts"][0]["text"] for content in build_contents(said, [], "hi", now=now)]
    assert texts[0] == "[Thursday 2 July, 00:30]" and texts[-2].endswith("Wednesday 30 December, 12:00]")


async def test_a_fact_from_summer_has_its_own_day(tmp_path: Path) -> None:
    class Memory:
        enabled = True

        def __getattr__(self, name: str) -> Any:
            if name in ("learned", "core_facts"):
                raise AttributeError(name)
            return lambda *_a, **_kw: "" if name == "read_summary" else [
                {"kind": "fact", "content": "The user moved.", "ts": "2026-07-01T22:30:00+00:00"}]

    model = _FakeModel({"reply": "Hm."})
    brain = CompanionBrain(AppConfig(), model, ChatHistory(tmp_path / "history"), Memory(), mood_path=tmp_path / "mood.json",
                           clock=lambda: WINTER.astimezone(), schema=object())
    await brain.companion_turn("when did i move?")
    assert "The user moved. (saved 2026-07-02)" in model.calls[0]["contents"][0]["parts"][0]["text"]


def test_a_clock_of_another_zone_keeps_its_zone() -> None:
    tokyo = timezone(timedelta(hours=9))
    assert zone_of(WINTER.astimezone(tokyo)) is tokyo and zone_of(WINTER) is timezone.utc
    real = ZoneInfo("Europe/Berlin")
    assert zone_of(WINTER.astimezone(real)) is real and zone_of(WINTER.astimezone()) is None
