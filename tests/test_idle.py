"""Offline tests for core.idle (clock injected as float seconds)."""

from __future__ import annotations

from pathlib import Path
import random

from core.config import AppConfig, IdleSection
from core.idle import NO_REPEAT, SEEDS, IdleController, IdleState


class _Quota:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok

    def can_proactive(self, now: object = None) -> bool:
        return self.ok


def _ctl(tmp_path: Path, **idle: object) -> IdleController:
    cfg = AppConfig(idle=IdleSection(**idle))  # type: ignore[arg-type]
    return IdleController(cfg, state_path=tmp_path / "idle_state.json", rng=random.Random(7), start=0.0)


def test_sleep_thresholds_and_wake(tmp_path: Path) -> None:
    c = _ctl(tmp_path, sleepy_after_s=300, asleep_after_s=600)
    assert c.tick(100, last_interaction=0) in (None, "blink")
    assert c.state is IdleState.AWAKE
    assert c.tick(300, last_interaction=0) == "drift" and c.state is IdleState.SLEEPY
    assert c.tick(400, last_interaction=0) is None
    assert c.tick(600, last_interaction=0) == "sleep" and c.state is IdleState.ASLEEP
    assert c.tick(700, last_interaction=0) is None
    assert c.tick(701, last_interaction=701) == "wake" and c.state is IdleState.AWAKE


def test_cursor_movement_wakes(tmp_path: Path) -> None:
    c = _ctl(tmp_path)
    c.tick(700, last_interaction=0)
    assert c.state is IdleState.ASLEEP
    assert c.tick(701, last_interaction=0, cursor_speed=5) is None  # jitter ignored
    assert c.tick(702, last_interaction=0, cursor_speed=400) == "wake"


def test_blinks_while_awake(tmp_path: Path) -> None:
    c = _ctl(tmp_path)
    hints = [c.tick(float(t), last_interaction=float(t)) for t in range(0, 60)]
    assert 5 <= hints.count("blink") <= 20 and set(hints) <= {None, "blink"}


def test_proactive_cooldown(tmp_path: Path) -> None:
    c = _ctl(tmp_path, proactive_min_s=180, proactive_max_s=420, proactive_max_per_hour=10)
    assert 180 <= c.next_proactive_at <= 420
    assert c.maybe_proactive(c.next_proactive_at - 1, _Quota()) is None
    t = c.next_proactive_at
    assert c.maybe_proactive(t, _Quota()) is not None
    assert 180 <= c.next_proactive_at - t <= 420
    assert c.maybe_proactive(t + 1, _Quota()) is None


def test_proactive_hourly_cap(tmp_path: Path) -> None:
    c = _ctl(tmp_path, proactive_min_s=1, proactive_max_s=1, proactive_max_per_hour=2)
    assert c.maybe_proactive(10, _Quota())
    assert c.maybe_proactive(20, _Quota())
    assert c.maybe_proactive(30, _Quota()) is None
    assert c.maybe_proactive(3611, _Quota())  # first one aged out


def test_proactive_respects_quota_reserve(tmp_path: Path) -> None:
    c = _ctl(tmp_path, proactive_min_s=1, proactive_max_s=1)
    assert c.maybe_proactive(10, _Quota(ok=False)) is None
    assert c.maybe_proactive(10, _Quota(ok=True)) is not None


def test_no_proactive_while_asleep(tmp_path: Path) -> None:
    c = _ctl(tmp_path, proactive_min_s=1, proactive_max_s=1)
    c.tick(700, last_interaction=0)
    assert c.maybe_proactive(700, _Quota()) is None


def test_seed_rotation_never_repeats_last_four_and_persists(tmp_path: Path) -> None:
    c = _ctl(tmp_path, proactive_min_s=1, proactive_max_s=1, proactive_max_per_hour=1000)
    texts = {s.text: s.id for s in SEEDS}
    used: list[str] = []
    for i in range(40):
        seed = c.maybe_proactive(10.0 + i * 2, _Quota())
        assert seed is not None
        sid = texts[seed]
        assert sid not in used[-NO_REPEAT:]
        used.append(sid)
    reloaded = _ctl(tmp_path)
    assert reloaded.recent_seed_ids == used[-NO_REPEAT:]


def test_screen_checkin_only_when_enabled(tmp_path: Path) -> None:
    off = _ctl(tmp_path)
    assert all(s.kind != "screen_checkin" for s in off.available_seeds())
    on = _ctl(tmp_path / "b", screen_checkin=True)
    assert any(s.kind == "screen_checkin" for s in on.available_seeds())


def test_seed_picker_is_used(tmp_path: Path) -> None:
    c = _ctl(tmp_path, proactive_min_s=1, proactive_max_s=1)
    seen: list = []

    def pick(cands):
        seen.extend(cands)
        return cands[-1]

    assert c.maybe_proactive(10, _Quota(), seed_picker=pick) == seen[-1].text
