"""Дедупликация: один заказ, опубликованный в пяти каналах, — одна пересылка.

Два уровня:
1. Точное совпадение SHA-256 от нормализованного текста — дёшево, ловит
   прямые репосты.
2. Fuzzy-сравнение с недавними сообщениями — ловит перепечатки, где
   добавили эмодзи, хэштеги и свой контакт.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from app.database.models import Message
from app.database.repository import Repository
from app.utils.text import similarity

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class DuplicateVerdict:
    is_duplicate: bool
    original_id: int | None = None
    original_channel: str | None = None
    ratio: float = 0.0
    method: str = "none"


class DeduplicationService:
    def __init__(
        self,
        repo: Repository,
        *,
        threshold: float = 0.85,
        lookback_days: int = 14,
    ) -> None:
        self._repo = repo
        self._threshold = threshold
        self._lookback_days = lookback_days

    async def check(self, message: Message) -> DuplicateVerdict:
        normalized = message.normalized_text or ""
        if not normalized:
            return DuplicateVerdict(is_duplicate=False)

        candidates = await self._repo.find_duplicate_candidates(
            content_hash=message.content_hash,
            since_days=self._lookback_days,
            exclude_id=message.id,
        )

        best: tuple[float, Message] | None = None
        for candidate in candidates:
            if candidate.id == message.id:
                continue
            if candidate.content_hash == message.content_hash:
                return DuplicateVerdict(
                    is_duplicate=True,
                    original_id=candidate.id,
                    original_channel=str(candidate.channel_id),
                    ratio=1.0,
                    method="exact_hash",
                )
            ratio = similarity(normalized, candidate.normalized_text or "")
            if best is None or ratio > best[0]:
                best = (ratio, candidate)

        if best and best[0] >= self._threshold:
            return DuplicateVerdict(
                is_duplicate=True,
                original_id=best[1].id,
                original_channel=str(best[1].channel_id),
                ratio=best[0],
                method="fuzzy",
            )
        return DuplicateVerdict(is_duplicate=False, ratio=best[0] if best else 0.0)
