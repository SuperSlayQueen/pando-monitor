"""Нормализация текста: используется и классификатором, и дедупликацией."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from difflib import SequenceMatcher

_URL_RE = re.compile(r"https?://\S+|t\.me/\S+|www\.\S+")
_MENTION_RE = re.compile(r"@[a-zA-Z0-9_]{3,}")
_HASHTAG_RE = re.compile(r"#\w+")
_PHONE_RE = re.compile(r"\+?\d[\d\s\-()]{8,}\d")
_MULTISPACE_RE = re.compile(r"\s+")
_NUM_SPACE_RE = re.compile(r"(?<=\d)[\s\u00a0](?=\d)")
_PUNCT_RE = re.compile(r"[^\w\s%/+@.-]", re.UNICODE)

#: Служебные слова, которые не несут смысла для дедупликации.
_STOPWORDS = frozenset(
    """
    и в во не что он на я с со как а то все она так его но да ты к у же вы за бы
    по только ее мне было вот от меня еще нет о из ему теперь когда даже ну вдруг
    ли если уже или ни быть был него до вас нибудь опять уж вам ведь там потом
    себя ничего ей может они тут где есть надо ней для мы тебя их чем была сам
    чтоб без будто чего раз тоже себе под жизнь будет ж тогда кто этот того
    потому этого какой совсем ним здесь этом один почти мой тем чтобы нее сейчас
    были куда зачем всех никогда можно при наконец два об другой хоть после над
    больше тот через эти нас про всего них какая много разве три эту моя впрочем
    хорошо свою этой перед иногда лучше чуть том нельзя такой им более всегда
    конечно всю между
    """.split()
)


def _strip_emoji(text: str) -> str:
    """Удаляет эмодзи и прочие пиктограммы по Unicode-категории."""
    return "".join(
        ch
        for ch in text
        if unicodedata.category(ch) not in {"So", "Sk", "Cf", "Cs", "Co"}
    )


def normalize_for_matching(text: str | None) -> str:
    """Лёгкая нормализация для сопоставления с ключевыми словами.

    Сохраняет структуру слов (нужна для regex с границами), но убирает
    регистр, ё и лишние пробелы.
    """
    if not text:
        return ""
    text = text.lower().replace("\u0451", "\u0435")  # ё -> е
    text = _strip_emoji(text)
    text = _MULTISPACE_RE.sub(" ", text)
    return text.strip()


def normalize_for_hash(text: str | None) -> str:
    """Агрессивная нормализация для дедупликации.

    Убирает ссылки, упоминания, хэштеги, телефоны, эмодзи, пунктуацию
    и стоп-слова — остаётся смысловой «скелет» объявления.
    """
    if not text:
        return ""
    text = text.lower().replace("\u0451", "\u0435")
    text = _URL_RE.sub(" ", text)
    text = _MENTION_RE.sub(" ", text)
    text = _HASHTAG_RE.sub(" ", text)
    text = _PHONE_RE.sub(" ", text)
    text = _strip_emoji(text)
    text = _NUM_SPACE_RE.sub("", text)  # "60 000" -> "60000"
    text = _PUNCT_RE.sub(" ", text)
    tokens = [t for t in text.split() if t and t not in _STOPWORDS and len(t) > 1]
    return " ".join(tokens)


def content_hash(text: str | None) -> str:
    """SHA-256 от нормализованного текста."""
    return hashlib.sha256(normalize_for_hash(text).encode("utf-8")).hexdigest()


def shingles(normalized: str, size: int = 3) -> set[str]:
    """Набор шинглов для fuzzy-сравнения (Jaccard)."""
    tokens = normalized.split()
    if len(tokens) < size:
        return {" ".join(tokens)} if tokens else set()
    return {" ".join(tokens[i : i + size]) for i in range(len(tokens) - size + 1)}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 1.0 if a == b else 0.0
    return len(a & b) / len(a | b)


def similarity(text_a: str, text_b: str) -> float:
    """Схожесть двух уже нормализованных текстов, 0.0-1.0.

    Комбинирует три взгляда на текст, потому что один и тот же заказ в разных
    каналах обычно перепечатан с добавлением эмодзи, хэштегов и своих контактов:

    * unigram Jaccard  -- устойчив к вставкам и перестановкам;
    * shingle Jaccard  -- ловит совпадение формулировок, а не только слов;
    * SequenceMatcher  -- посимвольное сходство как страховка.

    Берём максимум: для дедупликации важнее не пропустить дубль,
    чем строго измерить расстояние.
    """
    tokens_a, tokens_b = set(text_a.split()), set(text_b.split())
    scores = [
        _jaccard(tokens_a, tokens_b),
        _jaccard(shingles(text_a), shingles(text_b)),
        SequenceMatcher(None, text_a, text_b).ratio(),
    ]
    return max(scores)


def truncate(text: str, limit: int = 300) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "\u2026"
