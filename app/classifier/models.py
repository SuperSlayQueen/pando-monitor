"""Доменные модели классификации.

Модуль намеренно не зависит ни от aiogram, ни от SQLAlchemy —
классификатор можно тестировать и запускать изолированно.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Intent(str, Enum):
    """Намерение автора сообщения."""

    LOOKING_FOR_DESIGNER = "LOOKING_FOR_DESIGNER"
    LOOKING_FOR_SERVICE = "LOOKING_FOR_SERVICE"
    OFFERING_SERVICES = "OFFERING_SERVICES"
    JOB_SEEKER = "JOB_SEEKER"
    ADVERTISEMENT = "ADVERTISEMENT"
    EDUCATION = "EDUCATION"
    OTHER = "OTHER"


TARGET_INTENTS = frozenset(
    {Intent.LOOKING_FOR_DESIGNER, Intent.LOOKING_FOR_SERVICE}
)


class Category(str, Enum):
    """Категории дизайна. Новые добавляются сюда + в keywords.py + в .env topic id."""

    GRAPHIC_DESIGN = "graphic_design"
    BRANDING = "branding"
    INFOGRAPHIC = "infographic"
    PRESENTATION = "presentation"
    AI = "ai"
    NONE = "none"


#: Категории, включённые в MVP. Расширяется без изменения кода классификатора.
ACTIVE_CATEGORIES: tuple[Category, ...] = (
    Category.GRAPHIC_DESIGN,
    Category.BRANDING,
    Category.INFOGRAPHIC,
    Category.PRESENTATION,
    Category.AI,
)


class ProjectType(str, Enum):
    PROJECT = "PROJECT"
    PART_TIME_PROJECT = "PART_TIME_PROJECT"
    LONG_TERM_PROJECT = "LONG_TERM_PROJECT"
    FULL_TIME_EMPLOYMENT = "FULL_TIME_EMPLOYMENT"
    UNKNOWN = "UNKNOWN"


ACCEPTED_PROJECT_TYPES = frozenset(
    {
        ProjectType.PROJECT,
        ProjectType.PART_TIME_PROJECT,
        ProjectType.LONG_TERM_PROJECT,
        ProjectType.UNKNOWN,
    }
)


class Decision(str, Enum):
    FORWARD = "FORWARD"
    REVIEW = "REVIEW"
    IGNORE = "IGNORE"


@dataclass(slots=True)
class ScoreEntry:
    """Одно слагаемое итогового score — для объяснимости WHY_ACCEPTED/WHY_REJECTED."""

    reason: str
    points: int

    def __str__(self) -> str:  # pragma: no cover - формат вывода
        sign = "+" if self.points >= 0 else ""
        return f"{sign}{self.points} {self.reason}"


@dataclass(slots=True)
class ClassificationResult:
    intent: Intent = Intent.OTHER
    category: Category = Category.NONE
    category_scores: dict[str, int] = field(default_factory=dict)
    project_type: ProjectType = ProjectType.UNKNOWN
    score: int = 0
    decision: Decision = Decision.IGNORE
    matched_keywords: list[str] = field(default_factory=list)
    negative_keywords: list[str] = field(default_factory=list)
    breakdown: list[ScoreEntry] = field(default_factory=list)
    classifier: str = "rules"
    #: Заполняется, когда решение принято до подсчёта score (hard reject).
    reject_reason: str | None = None

    @property
    def should_forward(self) -> bool:
        return self.decision is Decision.FORWARD

    def explain(self) -> str:
        """Человекочитаемое объяснение решения (для /test, /recent, логов)."""
        head = "ACCEPTED" if self.should_forward else self.decision.value
        lines = [
            head,
            f"score={self.score}",
            f"intent={self.intent.value}",
            f"category={self.category.value}",
            f"project_type={self.project_type.value}",
            f"classifier={self.classifier}",
        ]
        if self.matched_keywords:
            lines.append(f"matched={self.matched_keywords}")
        if self.negative_keywords:
            lines.append(f"negative={self.negative_keywords}")
        if self.reject_reason:
            lines.append(f"reject_reason={self.reject_reason}")
        if self.breakdown:
            lines.append("breakdown:")
            lines.extend(f"  {entry}" for entry in self.breakdown)
        return "\n".join(lines)
