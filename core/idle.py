"""Idle / sleep state machine and proactive-turn scheduler (pure, clock-injected).

Times are plain float seconds (e.g. ``time.time()``) so tests can drive them directly.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
import json
import os
from pathlib import Path
import random
from typing import Protocol

from core.config import AppConfig

DEFAULT_IDLE_STATE_PATH = Path("memory/idle_state.json")
CURSOR_WAKE_SPEED = 50.0  # px/s; faster cursor movement counts as the user being present
BLINK_MIN_S = 3.0
BLINK_MAX_S = 8.0
NO_REPEAT = 4  # a seed is never reused while it is among the last 4 used


class IdleState(Enum):
    AWAKE = "awake"
    SLEEPY = "sleepy"
    ASLEEP = "asleep"


@dataclass(frozen=True, slots=True)
class Seed:
    id: str
    kind: str  # time_of_day | memory_callback | mood_checkin | screen_checkin
    text: str


SEEDS: tuple[Seed, ...] = (
    Seed("tod-greet", "time_of_day", "Comment on the time of day and what the user might be up to."),
    Seed("tod-break", "time_of_day", "Given the time of day, suggest a tiny break (water, stretch, snack)."),
    Seed("tod-vibe", "time_of_day", "Say something playful about how the day is going so far."),
    Seed("mem-callback", "memory_callback", "Bring up something you remember about the user and ask a follow-up."),
    Seed("mem-project", "memory_callback", "Ask how an ongoing project or plan of the user's is going."),
    Seed("mem-tease", "memory_callback", "Lightly tease the user about something you remember (kindly)."),
    Seed("mood-self", "mood_checkin", "Share how you (the orb) are feeling right now, in one line."),
    Seed("mood-user", "mood_checkin", "Ask how the user is feeling, casually."),
    Seed("mood-bored", "mood_checkin", "Act a little bored and try to start a fun mini conversation."),
    Seed("screen-peek", "screen_checkin", "Ask what the user is working on right now."),
    Seed("screen-focus", "screen_checkin", "Check whether the user is still focused or got distracted."),
)


class ProactiveQuota(Protocol):
    def can_proactive(self, now: object = None) -> bool: ...


SeedPicker = Callable[[Sequence[Seed]], Seed]


class IdleController:
    def __init__(
        self,
        config: AppConfig,
        *,
        state_path: Path | str = DEFAULT_IDLE_STATE_PATH,
        rng: random.Random | None = None,
        start: float = 0.0,
    ) -> None:
        self.cfg = config.idle
        self.state_path = Path(state_path)
        self.rng = rng or random.Random()
        self.state = IdleState.AWAKE
        self._activity_at = start
        self._next_blink = start + self.rng.uniform(BLINK_MIN_S, BLINK_MAX_S)
        self.recent_seed_ids: list[str] = []
        self.proactive_times: list[float] = []
        self.last_seed: Seed | None = None  # the seed maybe_proactive() picked last
        self.next_proactive_at = start + self._cooldown()
        self._load()
        if self.proactive_times:
            # A restart must not make the orb talk again sooner than the minimum cooldown.
            self.next_proactive_at = max(
                self.next_proactive_at, max(self.proactive_times) + self.cfg.proactive_min_s
            )

    @property
    def last_proactive_at(self) -> float | None:
        return max(self.proactive_times) if self.proactive_times else None

    # ----------------------------------------------------------- persistence

    def _load(self) -> None:
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(raw, dict):
            self.recent_seed_ids = [str(s) for s in raw.get("recent_seed_ids", [])][-NO_REPEAT:]
            self.proactive_times = [float(t) for t in raw.get("proactive_times", [])]

    def _save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(
                {
                    "recent_seed_ids": self.recent_seed_ids,
                    "proactive_times": self.proactive_times,
                    "last_proactive_at": self.last_proactive_at,
                }
            ),
            encoding="utf-8",
        )
        os.replace(tmp, self.state_path)

    # ------------------------------------------------------------- idle/sleep

    def _cooldown(self) -> float:
        return self.rng.uniform(self.cfg.proactive_min_s, self.cfg.proactive_max_s)

    def _state_for(self, idle_s: float) -> IdleState:
        if idle_s >= self.cfg.asleep_after_s:
            return IdleState.ASLEEP
        if idle_s >= self.cfg.sleepy_after_s:
            return IdleState.SLEEPY
        return IdleState.AWAKE

    def tick(self, now: float, last_interaction: float, cursor_speed: float = 0.0) -> str | None:
        """Advance the state machine; returns an animation hint or None.

        - ``"sleep"`` on entering ASLEEP, ``"drift"`` on entering SLEEPY,
        - ``"wake"`` on returning to AWAKE from SLEEPY/ASLEEP,
        - ``"blink"`` every 3-8 s while AWAKE.
        """
        if cursor_speed >= CURSOR_WAKE_SPEED:
            self._activity_at = max(self._activity_at, now)
        self._activity_at = max(self._activity_at, last_interaction)

        new_state = self._state_for(now - self._activity_at)
        old_state, self.state = self.state, new_state
        if new_state is not old_state:
            if new_state is IdleState.AWAKE:
                self._next_blink = now + self.rng.uniform(BLINK_MIN_S, BLINK_MAX_S)
                return "wake"
            return "sleep" if new_state is IdleState.ASLEEP else "drift"
        if new_state is IdleState.AWAKE and now >= self._next_blink:
            self._next_blink = now + self.rng.uniform(BLINK_MIN_S, BLINK_MAX_S)
            return "blink"
        return None

    # -------------------------------------------------------------- proactive

    def available_seeds(self) -> list[Seed]:
        return [
            s
            for s in SEEDS
            if s.id not in self.recent_seed_ids[-NO_REPEAT:]
            and (s.kind != "screen_checkin" or self.cfg.screen_checkin)
        ]

    def maybe_proactive(
        self,
        now: float,
        quota: ProactiveQuota,
        seed_picker: SeedPicker | None = None,
    ) -> str | None:
        """Return a seed text when a proactive turn is due, else None.

        Requires: not asleep, cooldown elapsed, fewer than ``proactive_max_per_hour``
        proactive turns in the last hour, and ``quota.can_proactive()``.
        """
        if self.state is IdleState.ASLEEP or now < self.next_proactive_at:
            return None
        self.proactive_times = [t for t in self.proactive_times if now - t < 3600.0]
        if len(self.proactive_times) >= self.cfg.proactive_max_per_hour:
            return None
        if not quota.can_proactive():
            return None
        candidates = self.available_seeds()
        if not candidates:
            return None
        seed = (seed_picker or self.rng.choice)(candidates)
        self.last_seed = seed

        self.recent_seed_ids = (self.recent_seed_ids + [seed.id])[-NO_REPEAT:]
        self.proactive_times.append(now)
        self.next_proactive_at = now + self._cooldown()
        self._save()
        return seed.text
