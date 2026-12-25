"""Offline tests for core.idle (clock injected as float seconds)."""

from __future__ import annotations

from pathlib import Path
import random

from core.config import AppConfig, IdleSection, load_config
from core.idle import NO_REPEAT, SEEDS, IdleController, IdleState


class _Quota:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok

    def can_proactive(self, now: object = None) -> bool:
        return self.ok


def _ctl(tmp_path: Path, **idle: object) -> IdleController:
    cfg = AppConfig(idle=IdleSection(**{"proactive_max_per_hour": 2, **idle}))  # type: ignore[arg-type]
    return IdleController(cfg, state_path=tmp_path / "idle_state.json", rng=random.Random(7), start=0.0)


def test_sleep_thresholds_and_wake(tmp_path: Path) -> None:
    c = _ctl(tmp_path, sleepy_after_s=300, asleep_after_s=600)
    states = []
    for now, last in ((299, 0), (300, 0), (599, 0), (600, 0), (701, 701), (702, 0)):  # activity never moves back
        c.tick(now, last_interaction=last)
        states.append(c.state)
    assert states == [IdleState.AWAKE, IdleState.SLEEPY, IdleState.SLEEPY, IdleState.ASLEEP,
                      IdleState.AWAKE, IdleState.AWAKE]


def test_proactive_cooldown(tmp_path: Path) -> None:
    c = _ctl(tmp_path, proactive_min_s=180, proactive_max_s=420, proactive_max_per_hour=10)
    assert 180 <= c.next_proactive_at <= 420
    assert c.maybe_proactive(c.next_proactive_at - 1, _Quota()) is None
    t = c.next_proactive_at
    c.tick(t, last_interaction=t)
    assert c.maybe_proactive(t, _Quota()) is not None
    assert 180 <= c.next_proactive_at - t <= 420
    c.tick(t + 1, last_interaction=t + 1)
    assert c.maybe_proactive(t + 1, _Quota()) is None


def test_proactive_hourly_cap(tmp_path: Path) -> None:
    c = _ctl(tmp_path, proactive_min_s=1, proactive_max_s=1, proactive_max_per_hour=2)
    said = []
    for now in (10, 20, 30, 3611):  # at the last one the first has aged out
        c.tick(now, last_interaction=now)
        said.append(c.maybe_proactive(now, _Quota()) is not None)
    assert said == [True, True, False, True]


def test_no_second_proactive_until_the_user_said_something(tmp_path: Path) -> None:
    c = _ctl(tmp_path, proactive_min_s=1, proactive_max_s=1, proactive_max_per_hour=10)
    c.tick(10, last_interaction=0)
    assert c.maybe_proactive(10, _Quota())
    c.tick(500, last_interaction=0)
    assert c.state is not IdleState.ASLEEP and c.maybe_proactive(500, _Quota()) is None
    c.tick(560, last_interaction=510)
    assert c.maybe_proactive(560, _Quota())


def test_proactive_respects_quota_reserve(tmp_path: Path) -> None:
    c = _ctl(tmp_path, proactive_min_s=1, proactive_max_s=1)
    assert c.maybe_proactive(10, _Quota(ok=False)) is None
    assert c.maybe_proactive(10, _Quota(ok=True)) is not None


def test_by_default_she_never_writes_twice_in_a_row(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[idle]\nproactive_min_s = 1\nproactive_max_s = 1\n", encoding="utf-8")
    c = IdleController(load_config(path), state_path=tmp_path / "idle_state.json", start=0.0)
    assert c.cfg.proactive_max_per_hour == IdleSection().proactive_max_per_hour == 0
    assert all(c.maybe_proactive(now, _Quota()) is None for now in range(2, 600, 30))


def test_no_proactive_while_asleep(tmp_path: Path) -> None:
    c = _ctl(tmp_path, proactive_min_s=1, proactive_max_s=1)
    c.tick(700, last_interaction=0)
    assert c.maybe_proactive(700, _Quota()) is None


def test_seed_rotation_never_repeats_last_four_and_persists(tmp_path: Path) -> None:
    c = _ctl(tmp_path, proactive_min_s=1, proactive_max_s=1, proactive_max_per_hour=1000)
    texts = {s.text: s.id for s in SEEDS}
    kinds = {s.id: s.kind for s in SEEDS}
    used: list[str] = []
    for i in range(40):
        c.tick(10.0 + i * 2, last_interaction=10.0 + i * 2)
        seed = c.maybe_proactive(10.0 + i * 2, _Quota())
        assert seed is not None
        sid = texts[seed]
        assert sid not in used[-NO_REPEAT:]
        assert not used or kinds[sid] != kinds[used[-1]]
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


def test_no_seed_asks_for_a_remark_on_the_time_of_day() -> None:
    """It would contradict the persona's time awareness rule."""
    assert not [s.id for s in SEEDS if "time of day" in s.text.lower()]
