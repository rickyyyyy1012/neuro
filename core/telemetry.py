"""JSONL request telemetry logger for neuro-chat."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys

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


def today_ok_count(
    path: Path | str = DEFAULT_REQUESTS_LOG,
    today_utc: datetime | None = None,
) -> int:
    """Return the count of ok=True entries logged on the current UTC day."""
    log_path = Path(path)
    if not log_path.exists():
        return 0

    target_date = (
        today_utc.astimezone(timezone.utc).date()
        if today_utc is not None
        else datetime.now(timezone.utc).date()
    )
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
                if entry_dt.tzinfo is None:
                    entry_dt = entry_dt.replace(tzinfo=timezone.utc)
                else:
                    entry_dt = entry_dt.astimezone(timezone.utc)
                if entry_dt.date() == target_date:
                    count += 1
    except Exception as exc:  # noqa: BLE001
        print(f"telemetry warning: failed to read request log: {exc}", file=sys.stderr)
        return 0

    return count
