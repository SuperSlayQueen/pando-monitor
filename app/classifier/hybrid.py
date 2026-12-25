"""HybridClassifier: правила первыми, AI — только для пограничных случаев.

Это экономит вызовы AI и, что важнее, ограничивает объём текста,
уходящего во внешний сервис: туда попадают только сообщения из
"серой зоны" (REVIEW), а не весь поток каналов.
"""

from __future__ import annotations

import logging

from app.classifier.ai import AIClassifier
from app.classifier.base import BaseClassifier, MessageContext
from app.classifier.models import ClassificationResult, Decision, ScoreEntry
from app.classifier.rules import RuleBasedClassifier

logger = logging.getLogger(__name__)


class HybridClassifier(BaseClassifier):
    name = "hybrid"

    def __init__(
        self,
        rules: RuleBasedClassifier,
        ai: AIClassifier | None = None,
        *,
        ai_enabled: bool = False,
        forward_threshold: int = 70,
        review_threshold: int = 50,
    ) -> None:
        self._rules = rules
        self._ai = ai
        self._ai_enabled = ai_enabled and ai is not None and ai.available
        self.forward_threshold = forward_threshold
        self.review_threshold = review_threshold

    @property
    def ai_active(self) -> bool:
        return self._ai_enabled

    async def classify(self, ctx: MessageContext) -> ClassificationResult:
        result = await self._rules.classify(ctx)

        # AI не вызывается для явных отказов и явных попаданий:
        # правила уже уверены, дополнительный вызов только тратит деньги
        # и без нужды отправляет текст наружу.
        if not self._ai_enabled or result.decision is not Decision.REVIEW:
            return result

        assert self._ai is not None
        ai_result = await self._ai.classify(ctx)
        if ai_result.reject_reason in {"ai_unavailable", "ai_error", "ai_bad_payload"}:
            return result

        # Итог — среднее с перевесом в сторону правил (они консервативнее).
        blended = max(0, min(100, round(result.score * 0.6 + ai_result.score * 0.4)))
        delta = blended - result.score
        result.breakdown.append(
            ScoreEntry(f"AI корректировка (ai_score={ai_result.score})", delta)
        )
        result.score = blended
        result.classifier = "hybrid"

        if result.score >= self.forward_threshold:
            result.decision = Decision.FORWARD
        elif result.score >= self.review_threshold:
            result.decision = Decision.REVIEW
        else:
            result.decision = Decision.IGNORE
        return result
