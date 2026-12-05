"""Интерфейс классификаторов.

RuleBasedClassifier -- работает всегда, без внешних сервисов.
AIClassifier        -- опционален, включается через AI_CLASSIFICATION_ENABLED.
HybridClassifier    -- правила первыми, AI только для пограничных случаев.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime

from app.classifier.models import ClassificationResult


@dataclass(slots=True)
class MessageContext:
    """Всё, что классификатору нужно знать о сообщении."""

    text: str
    posted_at: datetime | None = None
    channel_username: str | None = None
    has_media: bool = False


class BaseClassifier(ABC):
    name: str = "base"

    @abstractmethod
    async def classify(self, ctx: MessageContext) -> ClassificationResult:
        """Вернуть решение по сообщению. Не бросает исключений наружу."""
        raise NotImplementedError
