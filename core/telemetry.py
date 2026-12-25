"""JSONL request telemetry logger for neuro-chat."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import sys
import threading
from typing import Any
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
    source: str = "chat",
    tool_rounds: int | None = None,
    details: Mapping[str, Any] | None = None,
) -> None:
    """Append a single JSONL telemetry entry.

    ``source`` tags who spent the request (``"chat"``, ``"proactive"``, ...). ``tool_rounds`` is how many rounds of
    tool calls came before this request in its turn; left out for a request that could not use tools.
    ``details`` are further fields. Those of a Gemini request, each left out if there is nothing to say: ``thinking`` (the
    level), ``tokens`` (as Google counted them), ``finish`` (why it stopped, if not normally), ``attempt`` (from the second
    on), ``hedge`` (sent because the first took long) and ``unused`` (another answer came first).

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
        "source": source,
    }
    if tool_rounds is not None:
        entry["tool_rounds"] = tool_rounds
    entry.update(details or {})
    try:
        log_path = Path(path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception as exc:  # noqa: BLE001
        print(f"telemetry warning: failed to write request log: {exc}", file=sys.stderr)


OTHER_PROVIDERS = frozenset({"langsearch"})  # in the same log, but they do not use up Gemini's quota
NOT_COUNTED = ("rate_limited", "ConnectError", "ConnectTimeout")  # refused, or it never got there
RECENT_BYTES = 1_000_000  # of the log hold several days of both models' limits


def _counts(entry: dict) -> bool:
    """Whether an entry uses up Gemini's daily limit, by the numbers of AI Studio on 2026-12-23.

    A request that failed with a 5xx does, one that was refused with a 429 does not.
    """
    return not str(entry.get("error") or "").startswith(NOT_COUNTED) and entry.get("provider") not in OTHER_PROVIDERS


# Gemini free-tier daily quotas reset at midnight Pacific Time, not UTC.
# Notes: Google exposes no public endpoint for querying remaining quota, so this
# local count is an estimate; an HTTP 429 (RESOURCE_EXHAUSTED) is the only
# authoritative signal. Quota is tracked per model and per Google Cloud project, not per API
# key, so other keys/apps in the same project consume the same budget.
# On Windows, ZoneInfo needs the `tzdata` package (IANA data is not bundled).
QUOTA_TIMEZONE = ZoneInfo("America/Los_Angeles")


def quota_day(moment: datetime) -> date:
    """Return the quota day (Pacific calendar date) that ``moment`` falls in."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(QUOTA_TIMEZONE).date()


def _iter_entries(log_path: Path):
    with log_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(entry, dict):
                yield entry


def _entry_day(entry: dict) -> date | None:
    raw_ts = entry.get("ts")
    if not isinstance(raw_ts, str):
        return None
    try:
        return quota_day(datetime.fromisoformat(raw_ts.replace("Z", "+00:00")))
    except ValueError:
        return None


def count_by_source(
    day: date | None = None,
    *,
    path: Path | str = DEFAULT_REQUESTS_LOG,
    now: datetime | None = None,
) -> dict[str, int]:
    """Count Gemini's entries per ``source`` for one quota day (Pacific calendar date).

    ``day`` defaults to the current quota day (from ``now`` or the wall clock).
    Entries written before ``source`` existed count as ``"chat"``.
    """
    log_path = Path(path)
    if not log_path.exists():
        return {}
    target = day or quota_day(now or datetime.now(timezone.utc))
    counts: dict[str, int] = {}
    try:
        for entry in _iter_entries(log_path):
            if not _counts(entry) or _entry_day(entry) != target:
                continue
            source = str(entry.get("source") or "chat")
            counts[source] = counts.get(source, 0) + 1
    except Exception as exc:  # noqa: BLE001
        print(f"telemetry warning: failed to read request log: {exc}", file=sys.stderr)
        return {}
    return counts


class DailyUsage:
    """How many requests each Gemini model had today (since midnight Pacific Time), as Google counts them.

    It goes on reading the log where it stopped, so it can be asked before every request, and it starts near the end, because the
    log only grows. Safe to use from several threads.
    """

    def __init__(self, path: Path | str = DEFAULT_REQUESTS_LOG) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._forget()

    def _forget(self) -> None:
        self._read = 0  # bytes
        self._counts: Counter[tuple[date, str]] = Counter()

    def today(self, now: datetime | None = None) -> Counter[str]:
        """Model -> requests. A log that cannot be read now is no error: then it is what was known before."""
        day = quota_day(now or datetime.now(timezone.utc))
        with self._lock:
            try:
                self._read_on()
            except FileNotFoundError:
                self._forget()
            except OSError as exc:
                print(f"telemetry warning: failed to read request log: {exc}", file=sys.stderr)
            return Counter({model: count for (on, model), count in self._counts.items() if on == day})

    def _read_on(self) -> None:
        with self.path.open("rb") as f:
            size = f.seek(0, os.SEEK_END)
            if size < self._read:  # another file
                self._forget()
            if not self._read and size > RECENT_BYTES:
                f.seek(size - RECENT_BYTES)
                self._read = size - RECENT_BYTES + len(f.readline())  # a part of a line
            f.seek(self._read)
            new = f.read()
        new = new[: new.rfind(b"\n") + 1]  # the last line may still be being written
        self._read += len(new)
        for line in new.splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and _counts(entry) and (day := _entry_day(entry)) is not None:
                self._counts[day, str(entry.get("model") or "")] += 1


def requests_today(path: Path | str = DEFAULT_REQUESTS_LOG, *, now: datetime | None = None) -> int:
    """All of today's Gemini requests, whatever the model."""
    return DailyUsage(path).today(now).total()
