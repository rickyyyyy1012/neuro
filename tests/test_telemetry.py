"""Offline unit tests for core.telemetry."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from unittest.mock import patch

from core.telemetry import log_request, today_ok_count


def test_log_request_writes_valid_jsonl_and_creates_dir(tmp_path: Path) -> None:
    log_path = tmp_path / "logs" / "requests.jsonl"
    assert not log_path.parent.exists()

    log_request(
        provider="gemini",
        model="gemini-3.5-flash-lite",
        est_input_tokens=42,
        latency_ms=123.456,
        ok=True,
        error=None,
        path=log_path,
    )

    assert log_path.exists()
    lines = log_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1

    entry = json.loads(lines[0])
    assert set(entry.keys()) == {
        "ts",
        "provider",
        "model",
        "est_input_tokens",
        "latency_ms",
        "ok",
        "error",
    }
    parsed_ts = datetime.fromisoformat(entry["ts"])
    assert parsed_ts.tzinfo is not None
    assert entry["provider"] == "gemini"
    assert entry["model"] == "gemini-3.5-flash-lite"
    assert entry["est_input_tokens"] == 42
    assert entry["latency_ms"] == 123.46
    assert entry["ok"] is True
    assert entry["error"] is None


def test_today_ok_count_filters_failed_and_prior_days(tmp_path: Path) -> None:
    log_path = tmp_path / "requests.jsonl"
    now = datetime(2026, 12, 19, 15, 0, 0, tzinfo=timezone.utc)
    yesterday = now - timedelta(days=1)

    # Prior day ok=True (ignored)
    log_request(
        provider="gemini",
        model="m",
        est_input_tokens=10,
        latency_ms=10,
        ok=True,
        path=log_path,
        ts=yesterday,
    )
    # Today ok=False (ignored)
    log_request(
        provider="gemini",
        model="m",
        est_input_tokens=10,
        latency_ms=10,
        ok=False,
        error="rate_limited_429",
        path=log_path,
        ts=now,
    )
    # Today ok=True (counted)
    log_request(
        provider="gemini",
        model="m",
        est_input_tokens=10,
        latency_ms=10,
        ok=True,
        path=log_path,
        ts=now,
    )
    # Today ok=True (counted)
    log_request(
        provider="gemini",
        model="m",
        est_input_tokens=20,
        latency_ms=25,
        ok=True,
        path=log_path,
        ts=now + timedelta(hours=1),
    )

    assert today_ok_count(path=log_path, today_utc=now) == 2


def test_log_request_never_raises_on_io_error(tmp_path: Path, capsys) -> None:
    log_path = tmp_path / "requests.jsonl"
    with patch.object(Path, "open", side_effect=OSError("disk full")):
        log_request(
            provider="gemini",
            model="m",
            est_input_tokens=10,
            latency_ms=10,
            ok=True,
            path=log_path,
        )

    captured = capsys.readouterr()
    assert "telemetry warning" in captured.err
