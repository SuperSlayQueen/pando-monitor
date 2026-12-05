"""Rule-based классификатор.

Принцип: HIGH PRECISION > HIGH RECALL. Лучше пропустить сомнительный
заказ, чем завалить дизайнера мусором.

Ключевое отличие от наивного keyword-матчинга: сначала определяется
НАМЕРЕНИЕ автора, и только потом категория. "Я графический дизайнер,
предлагаю услуги" содержит нужный keyword, но intent=OFFERING_SERVICES,
поэтому сообщение отбрасывается до подсчёта score.
"""

from __future__ import annotations

import re

from app.classifier import keywords as kw
from app.classifier.ai_tasks import AI_DELIVERABLE, ai_task_evidence
from app.classifier.base import BaseClassifier, MessageContext
from app.classifier.models import (
    ACCEPTED_PROJECT_TYPES,
    ACTIVE_CATEGORIES,
    TARGET_INTENTS,
    Category,
    ClassificationResult,
    Decision,
    Intent,
    ProjectType,
    ScoreEntry,
)
from app.utils.text import normalize_for_matching

#: Порог, ниже которого текст считается слишком коротким для оценки.
MIN_MEANINGFUL_CHARS = 40


def _find_patterns(
    text: str, patterns: tuple[re.Pattern[str], ...]
) -> list[str]:
    """Возвращает список совпавших фрагментов (для объяснимости)."""
    found: list[str] = []
    for pattern in patterns:
        match = pattern.search(text)
        if match:
            found.append(match.group(0).strip())
    return found


def _find_substrings(text: str, needles: tuple[str, ...]) -> list[str]:
    return [n for n in needles if n in text]


_MENTION_OR_URL_RE = re.compile(r"@[a-z0-9_]+|https?://\S+|t\.me/\S+|#\w+")


def _strip_handles(text: str) -> str:
    """Убирает @упоминания, ссылки и хэштеги.

    Нужно там, где подстрока внутри ника даёт ложное срабатывание:
    контакт @smm_brand не означает, что заказ про SMM.
    """
    return _MENTION_OR_URL_RE.sub(" ", text)


def _find_excluded_directions(text: str) -> list[str]:
    """Чужие направления ищем только по границам слов и вне ников/ссылок."""
    haystack = _strip_handles(text)
    found: list[str] = []
    for needle in kw.EXCLUDED_DIRECTIONS:
        pattern = r"(?<![\w-])" + re.escape(needle) + r"(?![\w-])"
        if re.search(pattern, haystack):
            found.append(needle)
    return found


class RuleBasedClassifier(BaseClassifier):
    name = "rules"

    def __init__(
        self,
        *,
        forward_threshold: int = 70,
        review_threshold: int = 50,
        active_categories: tuple[Category, ...] = ACTIVE_CATEGORIES,
    ) -> None:
        self.forward_threshold = forward_threshold
        self.review_threshold = review_threshold
        self.active_categories = active_categories

    # -- public ------------------------------------------------------------

    async def classify(self, ctx: MessageContext) -> ClassificationResult:
        return self.classify_sync(ctx)

    def classify_sync(self, ctx: MessageContext) -> ClassificationResult:
        text = normalize_for_matching(ctx.text)
        result = ClassificationResult(classifier=self.name)

        if not text:
            result.reject_reason = "empty_text"
            result.decision = Decision.IGNORE
            return result

        intent, intent_evidence = self._detect_intent(text)
        result.intent = intent

        category, category_scores, category_matches = self._detect_category(text)
        result.category = category
        result.category_scores = category_scores

        project_type, project_evidence = self._detect_project_type(text)
        result.project_type = project_type

        result.matched_keywords = sorted(set(intent_evidence.positive + category_matches))
        result.negative_keywords = sorted(set(intent_evidence.negative))

        # --- hard rejects: решение принимается до подсчёта score ----------
        hard_reject = self._hard_reject_reason(
            text, intent, category, project_type
        )
        if hard_reject:
            result.reject_reason = hard_reject
            result.score = 0
            result.decision = Decision.IGNORE
            result.breakdown = [ScoreEntry(f"hard reject: {hard_reject}", 0)]
            return result

        # --- score --------------------------------------------------------
        breakdown = self._score(
            text=text,
            intent=intent,
            category=category,
            category_scores=category_scores,
            project_type=project_type,
        )
        score = max(0, min(100, sum(entry.points for entry in breakdown)))
        result.breakdown = breakdown
        result.score = score

        if score >= self.forward_threshold:
            result.decision = Decision.FORWARD
        elif score >= self.review_threshold:
            result.decision = Decision.REVIEW
        else:
            result.decision = Decision.IGNORE
            result.reject_reason = "low_score"
        return result

    # -- intent ------------------------------------------------------------

    class _IntentEvidence:
        __slots__ = ("positive", "negative")

        def __init__(self) -> None:
            self.positive: list[str] = []
            self.negative: list[str] = []

    def _detect_intent(self, text: str) -> tuple[Intent, "_IntentEvidence"]:
        evidence = self._IntentEvidence()

        offering = _find_patterns(text, kw.OFFERING_SERVICES_PATTERNS)
        job_seeker = _find_patterns(text, kw.JOB_SEEKER_PATTERNS)
        advert = _find_patterns(text, kw.ADVERTISEMENT_PATTERNS)
        education = _find_patterns(text, kw.EDUCATION_PATTERNS)
        looking_designer = _find_patterns(text, kw.LOOKING_FOR_DESIGNER_PATTERNS)
        looking_service = _find_patterns(text, kw.LOOKING_FOR_SERVICE_PATTERNS)

        evidence.positive.extend(looking_designer + looking_service)
        evidence.negative.extend(offering + job_seeker + advert + education)

        # Взвешенное голосование. Негативные намерения получают приоритет
        # при равенстве: контекст важнее наличия keyword.
        scores: dict[Intent, float] = {
            Intent.OFFERING_SERVICES: len(offering) * 1.6,
            Intent.JOB_SEEKER: len(job_seeker) * 1.8,
            Intent.ADVERTISEMENT: len(advert) * 1.5,
            Intent.EDUCATION: len(education) * 1.5,
            Intent.LOOKING_FOR_DESIGNER: len(looking_designer) * 1.4,
            Intent.LOOKING_FOR_SERVICE: len(looking_service) * 1.2,
        }

        best = max(scores.items(), key=lambda kv: kv[1])
        if best[1] <= 0:
            return Intent.OTHER, evidence

        # Явный конфликт: есть и запрос дизайнера, и предложение услуг.
        # Такое бывает у постов вида "я дизайнер, ищу дизайнера в команду" —
        # для MVP считаем это не нашим случаем.
        if offering and (looking_designer or looking_service):
            strong_request = any(
                marker in text
                for marker in ("нужен дизайнер", "ищем дизайнера", "требуется дизайнер", "нужен графический")
            )
            if not strong_request:
                return Intent.OFFERING_SERVICES, evidence

        return best[0], evidence

    # -- category ----------------------------------------------------------

    def _detect_category(
        self, text: str
    ) -> tuple[Category, dict[str, int], list[str]]:
        scores: dict[str, int] = {}
        all_matches: list[str] = []

        for category in self.active_categories:
            positives = kw.CATEGORY_POSITIVE.get(category, ())
            matched = _find_substrings(text, positives)
            if not matched:
                continue
            score = sum(kw.CATEGORY_WEIGHTS.get(m, 1) for m in matched)
            scores[category.value] = score
            all_matches.extend(matched)

        ai_evidence = ai_task_evidence(text) if Category.AI in self.active_categories else []
        if ai_evidence:
            # Explicit AI production takes priority over the deliverable's design category.
            scores[Category.AI.value] = max(scores.values(), default=0) + 5
            all_matches.extend(ai_evidence)

        if not scores:
            return Category.NONE, {}, []

        best_value = max(scores.items(), key=lambda kv: kv[1])[0]
        return Category(best_value), scores, all_matches

    # -- project type ------------------------------------------------------

    def _detect_project_type(self, text: str) -> tuple[ProjectType, list[str]]:
        employment = _find_substrings(text, kw.EMPLOYMENT_MARKERS)
        project = _find_substrings(text, kw.PROJECT_MARKERS)
        part_time = _find_substrings(text, kw.PART_TIME_MARKERS)
        long_term = _find_substrings(text, kw.LONG_TERM_MARKERS)
        evidence = employment + project

        # Сильные признаки штатной вакансии: их не перебивает слово "удалённо".
        strong_employment = [
            m
            for m in employment
            if m
            in (
                "в штат",
                "штатн",
                "оформление по тк",
                "по тк рф",
                "трудоустройств",
                "трудовой договор",
                "испытательный срок",
                "5/2",
                "полный рабочий день",
                "полная занятость",
                "full-time",
                "full time",
                "оклад",
                "соцпакет",
                "оформление в штат",
                "вакансия в компанию",
            )
        ]
        strong_project = [
            m
            for m in project
            if m
            in (
                "проектн",
                "разово",
                "разовая задача",
                "фриланс",
                "freelance",
                "аутсорс",
                "на аутсорс",
                "подряд",
                "за проект",
                "сдельн",
                "самозанят",
                "гпх",
                "по договору гпх",
                "долгосрочное сотрудничество",
            )
        ]

        if strong_employment and not strong_project:
            return ProjectType.FULL_TIME_EMPLOYMENT, evidence
        if long_term and strong_project:
            return ProjectType.LONG_TERM_PROJECT, evidence
        if part_time:
            return ProjectType.PART_TIME_PROJECT, evidence
        if strong_project or project:
            return ProjectType.PROJECT, evidence
        if employment:
            return ProjectType.FULL_TIME_EMPLOYMENT, evidence
        return ProjectType.UNKNOWN, evidence

    # -- hard rejects ------------------------------------------------------

    def _hard_reject_reason(
        self,
        text: str,
        intent: Intent,
        category: Category,
        project_type: ProjectType,
    ) -> str | None:
        if intent not in TARGET_INTENTS:
            return f"intent={intent.value}"
        if category is Category.NONE:
            return "no_active_category"
        if project_type not in ACCEPTED_PROJECT_TYPES:
            return "full_time_employment"

        # Чужое направление и при этом наша категория выражена слабо ->
        # это заказ не для нас (например "ищем UX/UI дизайнера, портфолио в фигме").
        excluded = _find_excluded_directions(text) if category is not Category.AI else []
        if excluded:
            own_strength = max(
                (kw.CATEGORY_WEIGHTS.get(m, 1) for m in _find_substrings(
                    text, kw.CATEGORY_POSITIVE.get(category, ())
                )),
                default=0,
            )
            if own_strength < 3:
                return f"excluded_direction:{excluded[0]}"
        return None

    # -- scoring -----------------------------------------------------------

    def _score(
        self,
        *,
        text: str,
        intent: Intent,
        category: Category,
        category_scores: dict[str, int],
        project_type: ProjectType,
    ) -> list[ScoreEntry]:
        entries: list[ScoreEntry] = []

        if intent is Intent.LOOKING_FOR_DESIGNER:
            entries.append(ScoreEntry("реальный запрос на дизайнера", 30))
        elif intent is Intent.LOOKING_FOR_SERVICE:
            entries.append(ScoreEntry("запрос на дизайн-услугу", 25))

        if _find_patterns(text, kw.SPECIFICITY_PATTERNS) or (
            category is Category.AI and AI_DELIVERABLE.search(text)
        ):
            entries.append(ScoreEntry("конкретная задача", 20))

        category_points = {
            Category.GRAPHIC_DESIGN: 15,
            Category.BRANDING: 15,
            Category.INFOGRAPHIC: 15,
            Category.PRESENTATION: 10,
            Category.AI: 15,
        }
        entries.append(
            ScoreEntry(
                f"категория {category.value}", category_points.get(category, 0)
            )
        )

        # Вторая категория подтверждает, что пост про дизайн, а не случайное слово.
        if len(category_scores) > 1:
            entries.append(ScoreEntry("подтверждение второй категорией", 5))

        # Много разных маркеров категории -> развёрнутое описание задачи,
        # даже если в тексте нет цифр и дедлайна.
        category_matches = _find_substrings(
            text, kw.CATEGORY_POSITIVE.get(category, ())
        )
        if len(category_matches) >= 3:
            entries.append(ScoreEntry("развёрнутое описание задачи", 10))

        if _find_patterns(text, kw.BUDGET_PATTERNS):
            entries.append(ScoreEntry("указан бюджет", 10))
        if _find_patterns(text, kw.DEADLINE_PATTERNS):
            entries.append(ScoreEntry("указан дедлайн", 5))
        if _find_patterns(text, kw.WORK_FORMAT_PATTERNS):
            entries.append(ScoreEntry("указан формат работы", 5))
        if _find_patterns(text, kw.CONTACT_PATTERNS):
            entries.append(ScoreEntry("указан контакт заказчика", 5))

        if project_type in (ProjectType.PROJECT, ProjectType.LONG_TERM_PROJECT):
            entries.append(ScoreEntry(f"формат {project_type.value}", 5))

        # --- штрафы -------------------------------------------------------
        excluded = _find_excluded_directions(text) if category is not Category.AI else []
        if excluded:
            entries.append(
                ScoreEntry(f"упоминание чужого направления: {excluded[0]}", -30)
            )

        suspicious = _find_patterns(text, kw.SUSPICIOUS_PATTERNS)
        if suspicious:
            entries.append(
                ScoreEntry(f"подозрительный пост: {suspicious[0]}", -20)
            )

        if len(text) < MIN_MEANINGFUL_CHARS:
            entries.append(ScoreEntry("слишком мало информации", -20))

        if project_type is ProjectType.UNKNOWN and not _find_patterns(
            text, kw.WORK_FORMAT_PATTERNS
        ):
            entries.append(ScoreEntry("формат работы не определён", -5))

        return entries
