"""Обёртка над Bot API: rate limiting, retry с exponential backoff.

Мы НЕ обходим лимиты Telegram. TelegramRetryAfter — это указание сервера
подождать, и мы ждём ровно столько, сколько он просит. Количество попыток
ограничено: бесконечных retry нет.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from typing import TypeVar

from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")

#: Telegram разрешает ~30 сообщений в секунду суммарно и ~20/минуту в одну группу.
#: Держимся заметно ниже: очередь всё равно небольшая.
MESSAGES_PER_SECOND = 0.3
MAX_ATTEMPTS = 5
MAX_BACKOFF_SECONDS = 60.0
#: Дольше этого ждать по RetryAfter не имеет смысла внутри одного вызова —
#: задача откладывается, а не блокирует очередь на часы.
MAX_RETRY_AFTER_SECONDS = 300


class PermanentTelegramError(Exception):
    """Ошибка, которую бессмысленно повторять (нет прав, чат не найден)."""


class RateLimiter:
    """Простой последовательный лимитер: не более N операций в секунду."""

    def __init__(self, rate_per_second: float = MESSAGES_PER_SECOND) -> None:
        self._interval = 1.0 / rate_per_second
        self._lock = asyncio.Lock()
        self._last_call = 0.0

    async def acquire(self) -> None:
        async with self._lock:
            loop = asyncio.get_running_loop()
            now = loop.time()
            wait = self._last_call + self._interval - now
            if wait > 0:
                await asyncio.sleep(wait)
                now = loop.time()
            self._last_call = now


async def with_retry(
    operation: Callable[[], Awaitable[T]],
    *,
    description: str,
    limiter: RateLimiter | None = None,
    max_attempts: int = MAX_ATTEMPTS,
) -> T:
    """Выполнить операцию Telegram API с ограниченным числом повторов."""
    last_error: Exception | None = None

    for attempt in range(1, max_attempts + 1):
        if limiter is not None:
            await limiter.acquire()
        try:
            return await operation()

        except TelegramRetryAfter as exc:
            if exc.retry_after > MAX_RETRY_AFTER_SECONDS:
                logger.error(
                    "%s: retry_after=%ss is too long, giving up",
                    description,
                    exc.retry_after,
                )
                raise
            logger.warning(
                "%s: rate limited by Telegram, waiting %ss (attempt %d/%d)",
                description,
                exc.retry_after,
                attempt,
                max_attempts,
            )
            await asyncio.sleep(exc.retry_after + 1)
            last_error = exc

        except TelegramForbiddenError as exc:
            # Нет прав / бота выгнали — повторять бесполезно.
            raise PermanentTelegramError(str(exc)) from exc

        except TelegramBadRequest as exc:
            message = str(exc).lower()
            transient = "too many requests" in message
            if not transient:
                raise PermanentTelegramError(str(exc)) from exc
            last_error = exc

        except (TelegramNetworkError, asyncio.TimeoutError) as exc:
            backoff = min(2 ** (attempt - 1), MAX_BACKOFF_SECONDS)
            backoff += random.uniform(0, 0.5)  # джиттер против синхронных retry
            logger.warning(
                "%s: network issue (%s), retry in %.1fs (attempt %d/%d)",
                description,
                type(exc).__name__,
                backoff,
                attempt,
                max_attempts,
            )
            await asyncio.sleep(backoff)
            last_error = exc

        except TelegramAPIError as exc:
            last_error = exc
            logger.error("%s: telegram api error: %s", description, exc)
            break

    assert last_error is not None
    raise last_error
