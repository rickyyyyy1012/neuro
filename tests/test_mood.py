"""Offline tests for core.mood."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core.mood import MoodState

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


def test_apply_delta_clamps() -> None:
    m = MoodState(energy=0.95, mischief=0.05, updated_at=T0)
    m.apply_delta({"energy": 0.2, "mischief": -0.2})
    assert (m.energy, m.mischief) == (1.0, 0.0)
    m.apply_delta({"energy": -0.1})
    assert m.energy == pytest.approx(0.9)


def test_decay_pulls_toward_half_at_rate() -> None:
    m = MoodState(energy=0.9, mischief=0.2, updated_at=T0)
    m.decay(T0 + timedelta(hours=2))
    assert m.energy == pytest.approx(0.84)
    assert m.mischief == pytest.approx(0.26)
    assert m.updated_at == T0 + timedelta(hours=2)


def test_decay_never_overshoots_neutral() -> None:
    m = MoodState(energy=0.52, mischief=0.49, updated_at=T0)
    m.decay(T0 + timedelta(hours=10))
    assert (m.energy, m.mischief) == (0.5, 0.5)


def test_describe() -> None:
    text = MoodState(energy=0.8, mischief=0.2, updated_at=T0).describe()
    assert "energy high" in text and "mischief low" in text
