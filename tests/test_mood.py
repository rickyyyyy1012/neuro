"""Offline tests for core.mood."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core.mood import HALF_LIFE_H, MoodState

T0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def test_defaults_neutral_when_file_missing_or_corrupt(tmp_path: Path) -> None:
    assert MoodState.load(tmp_path / "nope.json").energy == 0.5
    bad = tmp_path / "mood.json"
    bad.write_text("{not json", encoding="utf-8")
    m = MoodState.load(bad)
    assert (m.energy, m.mischief) == (0.5, 0.5)


def test_save_load_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "memory" / "mood.json"
    MoodState(energy=0.8, mischief=0.1, updated_at=T0).save(path)
    m = MoodState.load(path)
    assert (m.energy, m.mischief, m.updated_at) == (0.8, 0.1, T0)


def test_apply_delta_counts_in_full_from_neutral_and_never_leaves_the_range() -> None:
    m = MoodState(energy=0.5, mischief=0.5, updated_at=T0)
    m.apply_delta({"energy": 0.2, "mischief": -0.1})
    assert (m.energy, m.mischief) == (pytest.approx(0.7), pytest.approx(0.4))
    for _ in range(50):
        m.apply_delta({"energy": 0.2, "mischief": -0.2})
        assert 0.0 <= m.mischief < m.energy <= 1.0


def test_a_long_good_chat_does_not_stick_at_the_end_and_one_bad_message_still_shows() -> None:
    m = MoodState(energy=1.0, mischief=1.0, updated_at=T0)
    for _ in range(100):  # what the model answers to most messages
        m.apply_delta({"energy": 0.05, "mischief": 0.05})
    assert 0.6 < m.energy < 0.8
    before = m.energy
    m.apply_delta({"energy": -0.1})
    assert m.energy < before - 0.1


def test_decay_halves_the_distance_to_neutral() -> None:
    m = MoodState(energy=0.9, mischief=0.2, updated_at=T0)
    m.decay(T0 + timedelta(hours=HALF_LIFE_H))
    assert m.energy == pytest.approx(0.7)
    assert m.mischief == pytest.approx(0.35)
    assert m.updated_at == T0 + timedelta(hours=HALF_LIFE_H)


def test_decay_never_overshoots_neutral() -> None:
    m = MoodState(energy=0.52, mischief=0.49, updated_at=T0)
    m.decay(T0 + timedelta(hours=10))
    assert 0.5 <= m.energy < 0.501 and 0.499 < m.mischief <= 0.5


def test_describe() -> None:
    text = MoodState(energy=0.8, mischief=0.2, updated_at=T0).describe()
    assert "energy high" in text and "mischief low" in text


def test_mood_history_has_a_line_per_change_and_per_hour(tmp_path) -> None:
    from datetime import datetime, timedelta, timezone

    from core.mood import MOOD_HISTORY_NAME, MoodState, read_mood_history, record_mood

    now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    MoodState(energy=0.5, mischief=0.5, updated_at=now).save(tmp_path / "mood.json")
    assert read_mood_history(tmp_path) == []
    assert record_mood(tmp_path, now)
    assert not record_mood(tmp_path, now + timedelta(minutes=59))
    assert record_mood(tmp_path, now + timedelta(minutes=60))
    MoodState(energy=0.8, mischief=0.5, updated_at=now + timedelta(minutes=61)).save(tmp_path / "mood.json")
    assert record_mood(tmp_path, now + timedelta(minutes=61))
    with (tmp_path / MOOD_HISTORY_NAME).open("a", encoding="utf-8") as f:
        f.write("half a li")
    assert [p["energy"] for p in read_mood_history(tmp_path)] == [0.5, 0.5, 0.8]
