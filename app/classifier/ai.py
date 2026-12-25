"""Опциональный LLM-классификатор.

ВАЖНО (privacy): этот модуль отправляет текст сообщения во внешний сервис.
Он ВЫКЛЮЧЕН по умолчанию и включается только явно:

    AI_CLASSIFICATION_ENABLED=true
    AI_API_KEY=...

Если ключ не задан — классификатор недоступен, и HybridClassifier
молча работает только на правилах. Запуск MVP не требует никакого AI.

Данные каналов не используются для обучения моделей: запросы идут
в inference-эндпоинт, никакого fine-tuning/upload датасетов здесь нет.
"""

from __future__ import annotations

import json
import logging

from app.classifier.base import BaseClassifier, MessageContext
from app.classifier.models import (
    Category,
    ClassificationResult,
    Decision,
    Intent,
    ProjectType,
)

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """Ты классифицируешь объявления из Telegram-каналов с заказами для дизайнеров.

Верни СТРОГО JSON без markdown и без пояснений:
{"intent": "...", "category": "...", "project_type": "...", "score": 0-100}

intent: LOOKING_FOR_DESIGNER | LOOKING_FOR_SERVICE | OFFERING_SERVICES | JOB_SEEKER | ADVERTISEMENT | EDUCATION | OTHER
category: graphic_design | branding | infographic | presentation | ai | none
project_type: PROJECT | PART_TIME_PROJECT | LONG_TERM_PROJECT | FULL_TIME_EMPLOYMENT | UNKNOWN

Целевое сообщение — реальный заказ на графический дизайн, брендинг,
инфографику, презентации или AI-производство, с проектным (не штатным) форматом работы.
Категория ai: AI-креаторы изображений и видео, генерация визуала, вайбкодинг,
создание MVP, AI-продуктов, агентов, ботов и автоматизаций. Для таких заказов
упоминания разработки, сайтов или видео допустимы. Простое упоминание AI
в описании компании заказчика не делает задачу категорией ai.
Предложения услуг от дизайнеров, резюме, реклама, обучение, UX/UI, веб,
3D, motion, обычная разработка без AI-задачи — НЕ целевые, им ставь низкий score.
Приоритет точности: сомневаешься — снижай score."""


class AIClassifier(BaseClassifier):
    name = "ai"

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str,
        model: str,
        timeout: float = 20.0,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._timeout = timeout

    @property
    def available(self) -> bool:
        return bool(self._api_key)

    async def classify(self, ctx: MessageContext) -> ClassificationResult:
        result = ClassificationResult(classifier=self.name)
        if not self.available:
            result.reject_reason = "ai_unavailable"
            return result

        import httpx  # импорт внутри: httpx нужен только при включённом AI

        payload = {
            "model": self._model,
            "temperature": 0,
            "max_tokens": 200,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": ctx.text[:4000]},
            ],
        }
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.post(
                    f"{self._base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json=payload,
                )
                response.raise_for_status()
                content = response.json()["choices"][0]["message"]["content"]
            data = json.loads(content.strip().strip("`").removeprefix("json").strip())
        except Exception as exc:  # noqa: BLE001 - AI не должен ронять пайплайн
            logger.warning("AI classification failed: %s", type(exc).__name__)
            result.reject_reason = "ai_error"
            return result

        try:
            result.intent = Intent(data["intent"])
            result.category = Category(data["category"])
            result.project_type = ProjectType(data["project_type"])
            result.score = max(0, min(100, int(data["score"])))
        except (KeyError, ValueError, TypeError) as exc:
            logger.warning("AI returned unexpected payload: %s", exc)
            result.reject_reason = "ai_bad_payload"
            return result

        result.decision = (
            Decision.FORWARD
            if result.score >= 70
            else Decision.REVIEW
            if result.score >= 50
            else Decision.IGNORE
        )
        return result
