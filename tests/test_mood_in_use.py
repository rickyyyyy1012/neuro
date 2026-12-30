"""A mood file that is in use, as on Windows while another program reads it, is not a mood that was never saved."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import time
from typing import Any

import pytest

from core.files import IN_USE_WAITS_S
from core.mood import MOOD_HISTORY_NAME, MoodState, read_mood_history, record_mood
from tests.test_brain import NOW, _brain, _FakeModel


@pytest.fixture
def in_use(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """How many more times the file cannot be read."""
    left, real = [0], Path.read_text

    def read_text(path: Path, *args: Any, **kwargs: Any) -> str:
        if left[0] and path.name == "mood.json":
            left[0] -= 1
            raise PermissionError(13, "in use")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    return left


async def test_a_turn_reads_the_mood_as_soon_as_it_can(tmp_path: Path, in_use: list[int]) -> None:
    path = tmp_path / "memory" / "mood.json"
    MoodState(energy=0.9, mischief=0.1, updated_at=NOW).save(path)
    in_use[0] = len(IN_USE_WAITS_S)
    model = _FakeModel({"reply": "Hm."})
    await _brain(tmp_path, model).companion_turn("hi")
    assert "energy high (0.90), mischief low (0.10)" in model.calls[0]["system"]
    assert MoodState.load(path).energy > 0.8


async def test_a_mood_that_cannot_be_read_is_not_replaced(tmp_path: Path, in_use: list[int], capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "memory" / "mood.json"
    MoodState(energy=0.9, mischief=0.1, updated_at=NOW).save(path)
    before = path.read_bytes()
    in_use[0] = 1000
    brain = _brain(tmp_path, _FakeModel())
    result = await brain.companion_turn("hi")
    assert result.reply and result.mood["energy"] < 0.7  # the turn goes on, with a neutral mood
    assert path.read_bytes() == before and "could not read the mood" in capsys.readouterr().err
    in_use[0] = 0
    await brain.companion_turn("hi again")
    assert MoodState.load(path).energy > 0.85


def test_the_record_of_the_mood_has_no_neutral_point_for_it(tmp_path: Path, in_use: list[int]) -> None:
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    MoodState(energy=0.9, mischief=0.1, updated_at=now).save(tmp_path / "mood.json")
    assert record_mood(tmp_path, now)
    before = (tmp_path / MOOD_HISTORY_NAME).read_bytes()
    in_use[0] = 1000
    assert not record_mood(tmp_path, now + timedelta(hours=2))
    assert (tmp_path / MOOD_HISTORY_NAME).read_bytes() == before
    in_use[0] = 0
    assert record_mood(tmp_path, now + timedelta(minutes=61))
    assert [round(point["energy"], 1) for point in read_mood_history(tmp_path)] == [0.9, 0.8]  # it only calmed down


def test_a_mood_is_shown_although_it_cannot_be_read(tmp_path: Path, in_use: list[int]) -> None:
    MoodState(energy=0.9).save(tmp_path / "mood.json")
    in_use[0] = 1000
    assert MoodState.load(tmp_path / "mood.json").energy == 0.5
    with pytest.raises(PermissionError):
        MoodState.read(tmp_path / "mood.json")
