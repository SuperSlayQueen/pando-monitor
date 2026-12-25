"""Чтение и запись конфигурации источников."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)


class SourceStatus(str, Enum):
    """Статус доступа бота к источнику."""

    CONNECTED = "CONNECTED"
    WAITING_FOR_ACCESS = "WAITING_FOR_ACCESS"
    UNAVAILABLE = "UNAVAILABLE"
    DISABLED = "DISABLED"


ACCESS_HELP = (
    "Источник недоступен. В режиме account проверьте username публичного канала "
    "и сессию Telegram (SETUP.cmd). В режиме bot добавьте бота в канал. "
    "Проверка подключения: CHECK.cmd."
)


@dataclass(slots=True)
class ChannelConfig:
    username: str
    title: str | None = None
    enabled: bool = True
    channel_id: int | None = None
    priority: int = 3
    categories: list[str] = field(default_factory=list)
    note: str | None = None

    @property
    def normalized_username(self) -> str:
        return "@" + self.username.lstrip("@").lower()

    @property
    def status(self) -> SourceStatus:
        if not self.enabled:
            return SourceStatus.DISABLED
        if self.channel_id is not None:
            return SourceStatus.CONNECTED
        return SourceStatus.WAITING_FOR_ACCESS

    def to_dict(self) -> dict[str, object]:
        data: dict[str, object] = {
            "username": self.normalized_username,
            "title": self.title,
            "enabled": self.enabled,
            "channel_id": self.channel_id,
            "priority": self.priority,
            "categories": self.categories,
        }
        if self.note:
            data["note"] = self.note
        return data


def load_channels(path: Path) -> list[ChannelConfig]:
    if not path.exists():
        logger.warning("channels config not found at %s, starting empty", path)
        return []
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    items = raw.get("channels") or []
    channels: list[ChannelConfig] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict) or not item.get("username"):
            logger.warning("skipping malformed channel entry: %r", item)
            continue
        cfg = ChannelConfig(
            username=str(item["username"]),
            title=item.get("title"),
            enabled=bool(item.get("enabled", True)),
            channel_id=item.get("channel_id"),
            priority=int(item.get("priority", 3)),
            categories=list(item.get("categories") or []),
            note=item.get("note"),
        )
        if cfg.normalized_username in seen:
            logger.warning("duplicate channel %s ignored", cfg.normalized_username)
            continue
        seen.add(cfg.normalized_username)
        channels.append(cfg)
    logger.info("loaded %d channel(s) from %s", len(channels), path)
    return channels


def save_channels(path: Path, channels: list[ChannelConfig]) -> None:
    """Пишем атомарно: сначала во временный файл, затем rename."""
    payload = {"channels": [c.to_dict() for c in channels]}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    tmp.replace(path)
