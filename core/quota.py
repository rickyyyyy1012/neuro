"""Daily request quota guard for the companion (counts from Pacific midnight via telemetry)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from core.config import AppConfig
from core.telemetry import count_by_source, quota_day, today_ok_count


class QuotaGuard:
    """Keeps proactive (unprompted) turns from eating the user's share of the daily quota."""

    def __init__(self, config: AppConfig, *, log_path: Path | str | None = None) -> None:
        self.config = config
        self.log_path = Path(log_path) if log_path is not None else Path(config.paths.requests_log)

    def _now(self, now: datetime | None) -> datetime:
        return now or datetime.now(timezone.utc)

    def remaining(self, now: datetime | None = None) -> int:
        used = today_ok_count(self.log_path, now=self._now(now))
        return max(0, self.config.quota.daily_limit - used)

    def can_proactive(self, now: datetime | None = None) -> bool:
        return self.remaining(now) > self.config.quota.reserve_for_user

    def proactive_spent_today(self, now: datetime | None = None) -> int:
        current = self._now(now)
        counts = count_by_source(quota_day(current), path=self.log_path)
        return counts.get("proactive", 0)
