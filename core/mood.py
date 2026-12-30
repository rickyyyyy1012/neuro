"""Companion mood: two slow-moving 0..1 dials persisted to ``memory/mood.json``.

``memory/mood_history.jsonl`` keeps how they moved, for the dashboard: ``{"ts", "energy", "mischief"}`` per line.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Mapping

from core.files import read_if_there, replace_text

DEFAULT_MOOD_PATH = Path("memory/mood.json")
NEUTRAL = 0.5
HALF_LIFE_H = 2.0  # of the distance to neutral while nothing happens
SETTLE = 0.12  # how much of that distance every turn takes back: the model nudges up far more often than down
MOOD_HISTORY_NAME = "mood_history.jsonl"
HISTORY_INTERVAL_S = 3600.0
HISTORY_MIN_CHANGE = 0.02  # of either dial; smaller ones, such as the slow decay, wait for the hourly line


def _clamp(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, value))


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _nudged(value: float, delta: float) -> float:
    """``value`` after one turn. In the half towards which ``delta`` points, it counts less the closer the end is."""
    room = 1.0 - value if delta > 0 else value
    return _clamp(value - SETTLE * (value - NEUTRAL) + delta * min(1.0, 2.0 * room))


@dataclass(slots=True)
class MoodState:
    energy: float = NEUTRAL
    mischief: float = NEUTRAL
    updated_at: datetime = field(default_factory=_now)

    # ------------------------------------------------------------ persistence

    @classmethod
    def load(cls, path: Path | str = DEFAULT_MOOD_PATH) -> "MoodState":
        """``read``, to show the mood: a file that cannot be read now gives a neutral one too. Never save what comes of it."""
        try:
            return cls.read(path)
        except OSError:
            return cls()

    @classmethod
    def read(cls, path: Path | str = DEFAULT_MOOD_PATH) -> "MoodState":
        """Load from JSON; a missing or corrupt file gives a neutral mood. Raises OSError for one that cannot be read now."""
        text = read_if_there(Path(path), errors="replace")
        try:
            raw = json.loads(text or "")
            updated = datetime.fromisoformat(str(raw["updated_at"]))
            if updated.tzinfo is None:
                updated = updated.replace(tzinfo=timezone.utc)
            return cls(
                energy=_clamp(float(raw["energy"])),
                mischief=_clamp(float(raw["mischief"])),
                updated_at=updated,
            )
        except (ValueError, KeyError, TypeError):
            return cls()

    def save(self, path: Path | str = DEFAULT_MOOD_PATH) -> None:
        replace_text(Path(path), json.dumps(self.to_dict()))

    def to_dict(self) -> dict[str, Any]:
        return {
            "energy": round(self.energy, 4),
            "mischief": round(self.mischief, 4),
            "updated_at": self.updated_at.isoformat(),
        }

    # ---------------------------------------------------------------- changes

    def apply_delta(self, delta: Mapping[str, float]) -> None:
        """One turn: settle a little, then add ``delta['energy']`` / ``delta['mischief']``, less near an end."""
        self.energy = _nudged(self.energy, float(delta.get("energy", 0.0) or 0.0))
        self.mischief = _nudged(self.mischief, float(delta.get("mischief", 0.0) or 0.0))

    def decay(self, now: datetime | None = None) -> None:
        """Halve the distance of both dials to 0.5 for every ``HALF_LIFE_H`` since ``updated_at``."""
        now = now or _now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        hours = max(0.0, (now - self.updated_at).total_seconds() / 3600.0)
        left = 0.5 ** (hours / HALF_LIFE_H)
        self.energy = NEUTRAL + (self.energy - NEUTRAL) * left
        self.mischief = NEUTRAL + (self.mischief - NEUTRAL) * left
        self.updated_at = now

    def describe(self) -> str:
        """Short phrase for the system prompt, e.g. ``"energy high (0.80), mischief low (0.20)"``."""

        def level(v: float) -> str:
            if v >= 0.7:
                return "high"
            if v <= 0.3:
                return "low"
            return "medium"

        return (
            f"energy {level(self.energy)} ({self.energy:.2f}), "
            f"mischief {level(self.mischief)} ({self.mischief:.2f})"
        )


def read_mood_history(memory_dir: Path | str, limit: int = 500) -> list[dict[str, Any]]:
    """The last ``limit`` points, oldest first. A missing file or a damaged line is no error."""
    points: list[dict[str, Any]] = []
    try:
        lines = (Path(memory_dir) / MOOD_HISTORY_NAME).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines[-limit:]:
        try:
            raw = json.loads(line)
            ts = datetime.fromisoformat(str(raw["ts"]))
            points.append({
                "ts": (ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)).isoformat(),
                "energy": float(raw["energy"]), "mischief": float(raw["mischief"]),
            })
        except (ValueError, KeyError, TypeError):
            continue
    return points


def record_mood(memory_dir: Path | str, now: datetime) -> bool:
    """Append the mood of ``now`` if it changed since the last line, or that line is an hour old. Not if it cannot be read now."""
    folder = Path(memory_dir)
    try:
        mood = MoodState.read(folder / DEFAULT_MOOD_PATH.name)
    except OSError:
        return False
    mood.decay(now)
    last = read_mood_history(folder, limit=1)
    if last:
        age_s = (now - datetime.fromisoformat(last[0]["ts"])).total_seconds()
        moved = max(abs(mood.energy - last[0]["energy"]), abs(mood.mischief - last[0]["mischief"]))
        if age_s < HISTORY_INTERVAL_S and moved < HISTORY_MIN_CHANGE:
            return False
    point = {"ts": now.isoformat(), "energy": round(mood.energy, 4), "mischief": round(mood.mischief, 4)}
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / MOOD_HISTORY_NAME).open("a", encoding="utf-8") as f:
        f.write(json.dumps(point) + "\n")
    return True
