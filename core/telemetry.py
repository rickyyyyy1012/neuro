"""JSONL request telemetry logger for neuro-chat."""

from __future__ import annotations

from datetime import date, datetime, timezone
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

DEFAULT_REQUESTS_LOG = Path("logs/requests.jsonl")


def log_request(
    *,
    provider: str,
    model: str,
    est_input_tokens: int,
    latency_ms: float,
    ok: bool,
    error: str | None = None,
    path: Path | str = DEFAULT_REQUESTS_LOG,
    ts: datetime | None = None,
) -> None:
    """Append a single JSONL telemetry entry.

    Never raises if writing fails; logs the failure to stderr instead.
    Never include API keys or prompt contents in telemetry fields.
    """
    timestamp = ts.astimezone(timezone.utc) if ts is not None else datetime.now(timezone.utc)
    entry = {
        "ts": timestamp.isoformat(),
        "provider": provider,
        "model": model,
        "est_input_tokens": int(est_input_tokens),
        "latency_ms": round(float(latency_ms), 2),
        "ok": bool(ok),
        "error": error,
    }
    try:
        log_path = Path(path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception as exc:  # noqa: BLE001
        print(f"telemetry warning: failed to write request log: {exc}", file=sys.stderr)


# Gemini free-tier daily quotas reset at midnight Pacific Time, not UTC.
# Notes: Google exposes no public endpoint for querying remaining quota, so this
# local count is an estimate; an HTTP 429 (RESOURCE_EXHAUSTED) is the only
# authoritative signal. Quota is tracked per Google Cloud project, not per API
# key, so other keys/apps in the same project consume the same budget.
# On Windows, ZoneInfo needs the `tzdata` package (IANA data is not bundled).
QUOTA_TIMEZONE = ZoneInfo("America/Los_Angeles")


def quota_day(moment: datetime) -> date:
    """Return the quota day (Pacific calendar date) that ``moment`` falls in."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(QUOTA_TIMEZONE).date()


def today_ok_count(
    path: Path | str = DEFAULT_REQUESTS_LOG,
    today_utc: datetime | None = None,
    *,
    now: datetime | None = None,
) -> int:
    """Return the count of ok=True entries since the most recent midnight Pacific Time.

    ``now`` (or the legacy alias ``today_utc``) pins the current instant for tests.
    """
    log_path = Path(path)
    if not log_path.exists():
        return 0

    current = now or today_utc or datetime.now(timezone.utc)
    target_day = quota_day(current)
    count = 0
    try:
        with log_path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if entry.get("ok") is not True:
                    continue
                raw_ts = entry.get("ts")
                if not isinstance(raw_ts, str):
                    continue
                try:
                    entry_dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                except ValueError:
                    continue
                if quota_day(entry_dt) == target_day:
                    count += 1
    except Exception as exc:  # noqa: BLE001
        print(f"telemetry warning: failed to read request log: {exc}", file=sys.stderr)
        return 0

    return count
