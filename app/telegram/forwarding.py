"""Доставка отобранных заказов в рабочий чат.

Пересылается ОРИГИНАЛЬНОЕ сообщение штатным методом forwardMessage:
атрибуция источника сохраняется, медиа не перезаливается, ссылка на
оригинал не удаляется.

Заголовок-карточка идёт отдельным сообщением ПЕРЕД форвардом, потому что
forwardMessage не поддерживает собственный текст, а копирование через
copyMessage сняло бы атрибуцию.

Если у канала включена защита от пересылки — мы её не обходим: пишем
причину в лог и пропускаем сообщение.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest

from app.classifier.models import Category, ClassificationResult
from app.telegram.client import PermanentTelegramError, RateLimiter, with_retry

logger = logging.getLogger(__name__)

CATEGORY_LABELS: dict[Category, str] = {
    Category.GRAPHIC_DESIGN: "Графический дизайн",
    Category.INFOGRAPHIC: "Инфографика",
    Category.BRANDING: "Брендинг",
    Category.PRESENTATION: "Презентации",
    Category.AI: "AI",
    Category.NONE: "Uncategorized",
}

PROJECT_LABELS = {
    "PROJECT": "Project",
    "PART_TIME_PROJECT": "Part-time project",
    "LONG_TERM_PROJECT": "Long-term project",
    "UNKNOWN": "Format unknown",
}


@dataclass(slots=True)
class ForwardOutcome:
    status: str  # sent | skipped_protected | failed
    telegram_message_id: int | None = None
    topic_id: int | None = None
    error: str | None = None


def build_header(
    result: ClassificationResult, source: str | None
) -> str:
    lines = [
        f"\U0001f3af Подходит: {result.score}/100",
        f"\U0001f3f7 {CATEGORY_LABELS.get(result.category, result.category.value)}",
        f"\U0001f4bc {PROJECT_LABELS.get(result.project_type.value, result.project_type.value)}",
    ]
    if source:
        lines.append(f"\U0001f4cc {source}")
    return "\n".join(lines)


class ForwardingClient:
    def __init__(
        self,
        bot: Bot,
        *,
        target_chat_id: int,
        topic_map: dict[Category, int | None],
        send_header: bool = True,
        limiter: RateLimiter | None = None,
        source_mode: str = "bot",
    ) -> None:
        self._bot = bot
        self._target_chat_id = target_chat_id
        self._topic_map = topic_map
        self._send_header = send_header
        self._limiter = limiter or RateLimiter()
        self._source_mode = source_mode
        self._delivered: dict[str, ForwardOutcome] = {}

    def topic_for(self, category: Category) -> int | None:
        return self._topic_map.get(category)

    def set_topic(self, category: Category, topic_id: int | None) -> None:
        self._topic_map[category] = topic_id

    async def deliver(
        self,
        *,
        from_chat_id: int,
        message_id: int,
        result: ClassificationResult,
        source_label: str | None,
        protected_content: bool,
        text: str | None = None,
        source_url: str | None = None,
        delivery_key: str | None = None,
    ) -> ForwardOutcome:
        if delivery_key and delivery_key in self._delivered:
            return self._delivered[delivery_key]
        if protected_content:
            logger.info(
                "skipping message %s/%s: source has protected content, "
                "forwarding is disabled by the channel owner",
                from_chat_id,
                message_id,
            )
            return ForwardOutcome(
                status="skipped_protected",
                error="source channel has content protection enabled",
            )

        topic_id = self.topic_for(result.category)

        try:
            if self._source_mode == "account":
                if not source_url:
                    return ForwardOutcome(status="failed", error="Public source URL is missing")
                prefix = (build_header(result, source_label) + "\n\n") if self._send_header else ""
                suffix = f"\n\nИсточник: {source_url}"
                # Telegram's limit is in UTF-16 code units; emoji use two.
                budget = 4000 - len((prefix + suffix).encode("utf-16-le")) // 2
                body = (text or "").encode("utf-16-le")[:max(0, budget) * 2].decode("utf-16-le", errors="ignore")
                if body != (text or ""):
                    body = body.rstrip() + "…"
                sent = await with_retry(
                    lambda: self._bot.send_message(
                        chat_id=self._target_chat_id, message_thread_id=topic_id,
                        text=prefix + body + suffix, disable_web_page_preview=True,
                    ), description="send order card", limiter=self._limiter,
                )
                outcome = ForwardOutcome(status="sent", telegram_message_id=sent.message_id, topic_id=topic_id)
                if delivery_key:
                    self._delivered[delivery_key] = outcome
                    if len(self._delivered) > 1000:
                        del self._delivered[next(iter(self._delivered))]
                return outcome
            if self._send_header:
                header = build_header(result, source_label)
                await with_retry(
                    lambda: self._bot.send_message(
                        chat_id=self._target_chat_id,
                        message_thread_id=topic_id,
                        text=header,
                        disable_web_page_preview=True,
                    ),
                    description="send header card",
                    limiter=self._limiter,
                )

            sent = await with_retry(
                lambda: self._bot.forward_message(
                    chat_id=self._target_chat_id,
                    message_thread_id=topic_id,
                    from_chat_id=from_chat_id,
                    message_id=message_id,
                ),
                description="forward message",
                limiter=self._limiter,
            )
            return ForwardOutcome(
                status="sent",
                telegram_message_id=sent.message_id,
                topic_id=topic_id,
            )

        except PermanentTelegramError as exc:
            text = str(exc).lower()
            if "protected" in text or "can't be forwarded" in text:
                logger.info(
                    "message %s/%s cannot be forwarded (protected content)",
                    from_chat_id,
                    message_id,
                )
                return ForwardOutcome(status="skipped_protected", error=str(exc))
            logger.error("forward failed permanently: %s", exc)
            return ForwardOutcome(status="failed", error=str(exc))

        except TelegramBadRequest as exc:
            logger.error("forward rejected by Telegram: %s", exc)
            return ForwardOutcome(status="failed", error=str(exc))

        except Exception as exc:  # noqa: BLE001
            logger.exception("unexpected forwarding error")
            return ForwardOutcome(status="failed", error=f"{type(exc).__name__}: {exc}")
