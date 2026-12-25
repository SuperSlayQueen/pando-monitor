"""Сбор статистики для /status и /stats."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.config.settings import Settings
from app.database.repository import Repository, day_key


@dataclass(slots=True)
class PeriodStats:
    received: int = 0
    too_old: int = 0
    relevant: int = 0
    forwarded: int = 0
    duplicates: int = 0
    review: int = 0
    rejected: int = 0
    per_channel: dict[int | None, dict[str, int]] = field(default_factory=dict)


FIELDS = ("received", "too_old", "relevant", "forwarded", "duplicates", "review", "rejected")


def format_uptime(started_at: datetime, now: datetime) -> str:
    delta: timedelta = now - started_at
    days, rest = divmod(int(delta.total_seconds()), 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


class StatisticsService:
    def __init__(self, repo: Repository, settings: Settings) -> None:
        self._repo = repo
        self._settings = settings

    async def for_days(self, days: list[str]) -> PeriodStats:
        rows = await self._repo.stats_for_days(days)
        stats = PeriodStats()
        for row in rows:
            for name in FIELDS:
                setattr(stats, name, getattr(stats, name) + getattr(row, name))
            bucket = stats.per_channel.setdefault(
                row.channel_id, dict.fromkeys(FIELDS, 0)
            )
            for name in FIELDS:
                bucket[name] += getattr(row, name)
        return stats

    async def today(self, now: datetime) -> PeriodStats:
        return await self.for_days([day_key(now, self._settings.tz)])

    async def channel_health(self) -> tuple[int, int]:
        """(доступно, всего) — сколько источников реально подключено."""
        channels = await self._repo.list_channels()
        total = len(channels)
        connected = sum(1 for c in channels if c.status == "CONNECTED" and c.enabled)
        return connected, total
