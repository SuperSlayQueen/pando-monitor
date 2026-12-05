"""Извлечение данных из объекта сообщения Telegram."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from aiogram.types import Message as TgMessage

from app.utils.text import content_hash, normalize_for_hash


@dataclass(slots=True)
class ParsedPost:
    chat_id: int
    chat_username: str | None
    chat_title: str | None
    message_id: int
    text: str
    media_type: str | None
    posted_at: datetime
    content_hash: str
    normalized_text: str
    protected_content: bool

    @property
    def username_key(self) -> str | None:
        return f"@{self.chat_username.lower()}" if self.chat_username else None


def _media_type(message: TgMessage) -> str | None:
    for attr in (
        "photo",
        "video",
        "document",
        "animation",
        "audio",
        "voice",
        "video_note",
        "sticker",
    ):
        if getattr(message, attr, None):
            return attr
    return None


def parse_post(message: TgMessage) -> ParsedPost:
    """Достаёт текст поста (caption для медиа) и метаданные.

    Мы не скачиваем медиа: для классификации достаточно текста, а для
    доставки используется штатный forward, который переносит медиа
    силами Telegram.
    """
    text = (message.text or message.caption or "").strip()
    posted_at = message.date or datetime.now(tz=timezone.utc)
    if posted_at.tzinfo is None:
        posted_at = posted_at.replace(tzinfo=timezone.utc)

    return ParsedPost(
        chat_id=message.chat.id,
        chat_username=message.chat.username,
        chat_title=message.chat.title,
        message_id=message.message_id,
        text=text,
        media_type=_media_type(message),
        posted_at=posted_at.astimezone(timezone.utc),
        content_hash=content_hash(text),
        normalized_text=normalize_for_hash(text),
        protected_content=bool(message.has_protected_content or getattr(message.chat, "has_protected_content", False)),
    )
