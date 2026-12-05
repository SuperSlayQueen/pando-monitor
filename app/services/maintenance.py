"""Фоновые задачи: ретеншн данных, health-heartbeat, проверка источников."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from app.config.settings import Settings
from app.database.repository import Repository
from app.database.session import session_scope

logger = logging.getLogger(__name__)

RETENTION_INTERVAL_SECONDS = 6 * 60 * 60
HEARTBEAT_INTERVAL_SECONDS = 30


async def retention_loop(settings: Settings, stop: asyncio.Event) -> None:
    """Периодически чистит записи старше MESSAGE_RETENTION_DAYS."""
    while not stop.is_set():
        try:
            async with session_scope() as session:
                removed = await Repository(session).purge_old(
                    settings.message_retention_days
                )
            if removed:
                logger.info("retention: removed %d old message(s)", removed)
        except Exception:  # noqa: BLE001
            logger.exception("retention job failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=RETENTION_INTERVAL_SECONDS)
        except asyncio.TimeoutError:
            continue


async def heartbeat_loop(settings: Settings, stop: asyncio.Event) -> None:
    """Пишет метку времени в файл — на неё смотрит Docker healthcheck.

    Проверяется не факт существования процесса Python, а то, что основной
    цикл жив и способен ходить в базу.
    """
    while not stop.is_set():
        try:
            async with session_scope() as session:
                await Repository(session).last_message_time()
            settings.health_file.parent.mkdir(parents=True, exist_ok=True)
            settings.health_file.write_text(
                datetime.now(tz=timezone.utc).isoformat(), encoding="utf-8"
            )
        except Exception:  # noqa: BLE001
            logger.exception("heartbeat failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=HEARTBEAT_INTERVAL_SECONDS)
        except asyncio.TimeoutError:
            continue
