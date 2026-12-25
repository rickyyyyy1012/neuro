"""Offline tests for core.quota and telemetry source counting."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

from core.config import AppConfig, ModelSection, QuotaSection, load_config, save_config
from core.quota import QuotaGuard, daily_limit, model_now, models, remaining
from core.telemetry import DailyUsage, count_by_source, log_request, requests_today

# 2026-12-20 08:30 UTC == 00:30 PST on Dec 20 (just after the PT reset).
NOW = datetime(2026, 12, 20, 8, 30, tzinfo=timezone.utc)
# 07:30 UTC == 23:30 PST on Dec 19: previous quota day, even though same UTC date.
BEFORE_RESET = datetime(2026, 12, 20, 7, 30, tzinfo=timezone.utc)


def _log(
    path: Path, ts: datetime, *, ok: bool = True, source: str = "chat", model: str = "m", error: str | None = None
) -> None:
    log_request(provider="gemini", model=model, est_input_tokens=1, latency_ms=1, ok=ok, path=path, ts=ts, source=source, error=error)


def _config(limit: int = 500, reserve: int = 100, switch_at: int = 450, fallback: str = "f") -> AppConfig:
    return AppConfig(
        model=ModelSection(default="m", fallback=fallback),
        quota=QuotaSection(daily_limit=limit, reserve_for_user=reserve, switch_model_at=switch_at),
    )


def _guard(path: Path, limit: int = 10, reserve: int = 3) -> QuotaGuard:
    return QuotaGuard(_config(limit, reserve, fallback=""), log_path=path)


def test_log_request_writes_source_default_chat(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    log_request(provider="g", model="m", est_input_tokens=1, latency_ms=1, ok=True, path=path)
    assert json.loads(path.read_text().splitlines()[0])["source"] == "chat"


def test_count_by_source_uses_pt_day_and_legacy_entries(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    _log(path, NOW, source="proactive")
    _log(path, NOW, source="chat")
    _log(path, NOW, source="proactive", ok=False, error="rate_limited_429")
    _log(path, BEFORE_RESET, source="proactive")
    with path.open("a") as f:  # pre-`source` entry
        f.write(json.dumps({"ts": NOW.isoformat(), "ok": True}) + "\n")
    assert count_by_source(path=path, now=NOW) == {"proactive": 1, "chat": 2}


def test_remaining_respects_pt_boundary(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    for _ in range(4):
        _log(path, BEFORE_RESET)
    _log(path, NOW)
    guard = _guard(path)
    assert guard.remaining(NOW) == 9
    assert guard.remaining(BEFORE_RESET) == 6


def test_remaining_never_negative(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    for _ in range(12):
        _log(path, NOW)
    assert _guard(path).remaining(NOW) == 0


def test_can_proactive_keeps_reserve(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    guard = _guard(path, limit=10, reserve=3)
    for _ in range(6):
        _log(path, NOW)
    assert guard.remaining(NOW) == 4 and guard.can_proactive(NOW)
    _log(path, NOW)
    assert guard.remaining(NOW) == 3 and not guard.can_proactive(NOW)


def test_proactive_spent_today(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    _log(path, NOW, source="proactive")
    _log(path, NOW, source="proactive")
    _log(path, BEFORE_RESET, source="proactive")
    _log(path, NOW, source="chat")
    assert _guard(path).proactive_spent_today(NOW) == 2


# ------------------------------------------------------------ one limit per model


def test_what_google_counts(tmp_path: Path) -> None:
    """As in AI Studio: a request that ended in a 5xx or an unusable answer counts, one refused with a 429 does not."""
    path = tmp_path / "r.jsonl"
    _log(path, NOW)
    for error in ("ServerError 503", "ServerError 503 (retrying)", "invalid_json: {", "ReadTimeout",
                  "rate_limited_429", "rate_limited_429 (retrying)", "ConnectError (retrying)"):  # the last never got there
        _log(path, NOW, ok=False, error=error)
    _log(path, NOW, model="f")
    log_request(provider="langsearch", model="web-search", est_input_tokens=0, latency_ms=1, ok=True, path=path, ts=NOW)
    assert DailyUsage(path).today(NOW) == {"m": 5, "f": 1}
    assert requests_today(path, now=NOW) == 6


def test_the_usage_reads_on_where_it_stopped(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    usage = DailyUsage(path)
    assert usage.today(NOW) == {}  # no log yet
    _log(path, BEFORE_RESET)
    _log(path, NOW)
    assert usage.today(NOW) == {"m": 1} and usage.today(BEFORE_RESET) == {"m": 1}
    _log(path, NOW, model="f")
    assert usage.today(NOW) == {"m": 1, "f": 1} == usage.today(NOW)

    line = path.read_bytes().splitlines(keepends=True)[1]
    with path.open("ab") as f:
        f.write(b"not json\n[]\n" + line[:20])
    assert usage.today(NOW) == {"m": 1, "f": 1}  # half a line waits for the rest
    with path.open("ab") as f:
        f.write(line[20:])
    assert usage.today(NOW) == {"m": 2, "f": 1} == DailyUsage(path).today(NOW)

    path.write_bytes(line)  # a new, shorter log
    assert usage.today(NOW) == {"m": 1}
    path.unlink()
    assert usage.today(NOW) == {}


def test_a_long_log_is_read_from_near_its_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "r.jsonl"
    for _ in range(20):
        _log(path, BEFORE_RESET)
    _log(path, NOW)
    line = len(path.read_bytes().splitlines(keepends=True)[0])
    monkeypatch.setattr("core.telemetry.RECENT_BYTES", 5 * line + line // 2)
    usage = DailyUsage(path)
    assert usage.today(NOW) == {"m": 1} and usage.today(BEFORE_RESET) == {"m": 4}  # the half line is left out
    _log(path, NOW)
    assert usage.today(NOW) == {"m": 2}


def test_a_log_that_cannot_be_read_keeps_the_last_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "r.jsonl"
    _log(path, NOW)
    usage = DailyUsage(path)
    assert usage.today(NOW) == {"m": 1}

    def refuse(*_args: object, **_kw: object) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr(Path, "open", refuse)
    assert usage.today(NOW) == {"m": 1} and "failed to read" in capsys.readouterr().err


@pytest.mark.parametrize(("used", "model"), [
    ({}, "m"), ({"m": 449, "f": 0}, "m"), ({"m": 450, "f": 34}, "f"), ({"m": 500, "f": 449}, "f"),
    ({"m": 100, "f": 480}, "m"),
    ({"m": 450, "f": 450}, "m"), ({"m": 451, "f": 450}, "f"), ({"m": 460, "f": 499}, "m"),  # both near the end: the lower one
])
def test_which_model_answers(used: dict[str, int], model: str) -> None:
    assert model_now(_config(), used) == model


@pytest.mark.parametrize("config", [_config(switch_at=0), _config(fallback=""), _config(fallback="m")])
def test_without_a_second_model_it_stays(config: AppConfig) -> None:
    assert models(config) == ["m"] and daily_limit(config) == 500
    assert model_now(config, {"m": 499, "f": 3}) == "m" and remaining(config, {"m": 499, "f": 3}) == 1


def test_both_limits_count_for_what_is_left(tmp_path: Path) -> None:
    config, path = _config(limit=10, reserve=3, switch_at=8), tmp_path / "r.jsonl"
    assert daily_limit(config) == 20 and remaining(config, {"m": 12, "f": 4}) == 6  # over one limit is not less than nothing
    guard = QuotaGuard(config, log_path=path)
    for model in "m" * 9 + "f" * 7:
        _log(path, NOW, model=model)
    assert guard.remaining(NOW) == 4 and guard.can_proactive(NOW)
    _log(path, NOW, model="f")
    assert not guard.can_proactive(NOW)


def test_the_setting_is_saved(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("", encoding="utf-8")
    assert load_config(path).quota.switch_model_at == 450
    save_config(_config(switch_at=300), path)
    assert load_config(path).quota.switch_model_at == 300
