"""Offline tests for core.quota and telemetry source counting."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

from core.config import AppConfig, QuotaSection
from core.quota import QuotaGuard
from core.telemetry import count_by_source, log_request

# 2026-12-20 08:30 UTC == 00:30 PST on Dec 20 (just after the PT reset).
NOW = datetime(2026, 12, 20, 8, 30, tzinfo=timezone.utc)
# 07:30 UTC == 23:30 PST on Dec 19: previous quota day, even though same UTC date.
BEFORE_RESET = datetime(2026, 12, 20, 7, 30, tzinfo=timezone.utc)


def _log(path: Path, ts: datetime, *, ok: bool = True, source: str = "chat") -> None:
    log_request(provider="gemini", model="m", est_input_tokens=1, latency_ms=1, ok=ok, path=path, ts=ts, source=source)


def _guard(path: Path, limit: int = 10, reserve: int = 3) -> QuotaGuard:
    return QuotaGuard(AppConfig(quota=QuotaSection(daily_limit=limit, reserve_for_user=reserve)), log_path=path)


def test_log_request_writes_source_default_chat(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    log_request(provider="g", model="m", est_input_tokens=1, latency_ms=1, ok=True, path=path)
    assert json.loads(path.read_text().splitlines()[0])["source"] == "chat"


def test_count_by_source_uses_pt_day_and_legacy_entries(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    _log(path, NOW, source="proactive")
    _log(path, NOW, source="chat")
    _log(path, NOW, source="proactive", ok=False)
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
