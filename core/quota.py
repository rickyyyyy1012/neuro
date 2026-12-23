"""The daily limit of Gemini's free tier: which model has requests left, and what is kept for the user.

Google counts each model on its own, from midnight to midnight in Los Angeles. So when ``[model] default`` comes near its limit, the
fallback answers, with a limit of its own.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path

from core.config import AppConfig
from core.telemetry import DailyUsage, count_by_source, quota_day


def models(config: AppConfig) -> list[str]:
    """The models whose limits count: the default, and the fallback if it takes over for it."""
    default, fallback = config.model.default, config.model.fallback
    return [default, fallback] if config.quota.switch_model_at > 0 and fallback not in ("", default) else [default]


def daily_limit(config: AppConfig) -> int:
    """Requests a day, of all ``models`` together."""
    return config.quota.daily_limit * len(models(config))


def remaining(config: AppConfig, used: Mapping[str, int]) -> int:
    """How many of them are left. ``used``: ``DailyUsage.today``."""
    return sum(max(0, config.quota.daily_limit - used.get(model, 0)) for model in models(config))


def model_now(config: AppConfig, used: Mapping[str, int]) -> str:
    """The default until ``[quota] switch_model_at``, from then on the one that was used less."""
    default, *others = models(config)
    if used.get(default, 0) < config.quota.switch_model_at:
        return default
    return min([default, *others], key=lambda model: used.get(model, 0))


class QuotaGuard:
    """Keeps proactive (unprompted) turns from eating the user's share of the daily quota."""

    def __init__(self, config: AppConfig, *, log_path: Path | str | None = None) -> None:
        self.config = config
        self.log_path = Path(log_path) if log_path is not None else Path(config.paths.requests_log)
        self._usage = DailyUsage(self.log_path)

    def _now(self, now: datetime | None) -> datetime:
        return now or datetime.now(timezone.utc)

    def remaining(self, now: datetime | None = None) -> int:
        return remaining(self.config, self._usage.today(self._now(now)))

    def can_proactive(self, now: datetime | None = None) -> bool:
        return self.remaining(now) > self.config.quota.reserve_for_user

    def proactive_spent_today(self, now: datetime | None = None) -> int:
        current = self._now(now)
        counts = count_by_source(quota_day(current), path=self.log_path)
        return counts.get("proactive", 0)
