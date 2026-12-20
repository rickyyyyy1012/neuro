"""Companion mood: two slow-moving 0..1 dials persisted to ``memory/mood.json``."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any, Mapping

DEFAULT_MOOD_PATH = Path("memory/mood.json")
NEUTRAL = 0.5
DECAY_PER_HOUR = 0.03


def _clamp(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, value))


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _toward_neutral(value: float, step: float) -> float:
    if value > NEUTRAL:
        return max(NEUTRAL, value - step)
    return min(NEUTRAL, value + step)


@dataclass(slots=True)
class MoodState:
    energy: float = NEUTRAL
    mischief: float = NEUTRAL
    updated_at: datetime = field(default_factory=_now)

    # ------------------------------------------------------------ persistence

    @classmethod
    def load(cls, path: Path | str = DEFAULT_MOOD_PATH) -> "MoodState":
        """Load from JSON; a missing or corrupt file gives a neutral mood."""
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            updated = datetime.fromisoformat(str(raw["updated_at"]))
            if updated.tzinfo is None:
                updated = updated.replace(tzinfo=timezone.utc)
            return cls(
                energy=_clamp(float(raw["energy"])),
                mischief=_clamp(float(raw["mischief"])),
                updated_at=updated,
            )
        except (OSError, ValueError, KeyError, TypeError):
            return cls()

    def save(self, path: Path | str = DEFAULT_MOOD_PATH) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.to_dict()), encoding="utf-8")
        os.replace(tmp, target)

    def to_dict(self) -> dict[str, Any]:
        return {
            "energy": round(self.energy, 4),
            "mischief": round(self.mischief, 4),
            "updated_at": self.updated_at.isoformat(),
        }

    # ---------------------------------------------------------------- changes

    def apply_delta(self, delta: Mapping[str, float]) -> None:
        """Add ``delta['energy']`` / ``delta['mischief']`` and clamp to 0..1."""
        self.energy = _clamp(self.energy + float(delta.get("energy", 0.0) or 0.0))
        self.mischief = _clamp(self.mischief + float(delta.get("mischief", 0.0) or 0.0))

    def decay(self, now: datetime | None = None) -> None:
        """Pull both dials toward 0.5 by 0.03 per hour elapsed since ``updated_at``."""
        now = now or _now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        hours = max(0.0, (now - self.updated_at).total_seconds() / 3600.0)
        step = hours * DECAY_PER_HOUR
        self.energy = _toward_neutral(self.energy, step)
        self.mischief = _toward_neutral(self.mischief, step)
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
