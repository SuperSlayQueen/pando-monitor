"""Middleware: определение прав и мягкий антифлуд для команд."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import Message, TelegramObject

from app.config.settings import Settings


class AccessMiddleware(BaseMiddleware):
    """Кладёт в data флаг is_admin. Сами проверки — в хендлерах."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        data["is_admin"] = self._settings.is_admin(user.id if user else None)
        data["settings"] = self._settings
        return await handler(event, data)


class ThrottlingMiddleware(BaseMiddleware):
    """Не чаще одной команды в N секунд от одного пользователя."""

    def __init__(self, interval: float = 1.0) -> None:
        self._interval = interval
        self._last: dict[int, float] = {}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if user is not None and isinstance(event, Message):
            now = time.monotonic()
            previous = self._last.get(user.id, 0.0)
            if now - previous < self._interval:
                return None
            self._last[user.id] = now
        return await handler(event, data)
