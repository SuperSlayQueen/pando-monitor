"""Recognise commissioned AI production, rather than incidental AI mentions."""
import re

_AI = r"(?:(?:ai|ии)(?![ -]?(?:продукт|сервис|компан|стартап|бренд|агентств|проект))|нейросет\w*|midjourney|stable diffusion|comfyui|flux|dall[ -]?e|kling|runway|sora)"
_VISUAL = r"(?:изображени\w*|картин\w*|фото\w*|видео\w*|ролик\w*|креатив\w*|визуал\w*|контент\w*|баннер\w*)"
_BUILD = r"(?:разработ\w*|созда\w*|созд\w*|собра\w*|сборк\w*|сдела\w*|внедр\w*|интегр\w*|настро\w*|автоматиз\w*|mvp|прототип\w*)"

AI_TASK_PATTERNS = tuple(re.compile(pattern) for pattern in (
    r"\b(?:ai|ии)[ -]?(?:creator\w*|креатор\w*|художник\w*)\b",
    r"\b(?:нейрокреатор\w*|нейрохудожник\w*|нейрофотосесси\w*)\b",
    r"\b(?:вайб[ -]?код\w*|vibe[ -]?cod\w*)\b",
    r"\b(?:генераци\w*|генерир\w*|сгенерир\w*)\W+(?:\w+\W+){0,2}(?:изображени\w*|картин\w*|фото\w*|видео\w*|ролик\w*)\b",
    rf"\b{_VISUAL}\b.{{0,70}}\b{_AI}\b",
    rf"\b{_AI}\b.{{0,70}}\b{_VISUAL}\b",
    rf"\b{_BUILD}\b.{{0,90}}\b(?:ai|ии|llm)[ -]?(?:продукт\w*|сервис\w*|агент\w*|бот\w*|ассистент\w*|приложени\w*)\b",
    rf"\b(?:ai|ии|llm)[ -]?(?:продукт\w*|сервис\w*|агент\w*|бот\w*|ассистент\w*)\b.{{0,90}}\b{_BUILD}\b",
    rf"\b{_BUILD}\b.{{0,90}}\b(?:llm|rag|n8n|langchain|openai api|chatgpt api|lovable|bolt\.new)\b",
))

AI_DELIVERABLE = re.compile(rf"\b(?:{_VISUAL}|{_BUILD}|продукт\w*|сервис\w*|агент\w*|бот\w*|ассистент\w*|приложени\w*|лендинг\w*)\b")
_NO_AI = re.compile(r"\b(?:без\W+(?:ai|ии|нейросет\w*|midjourney)|(?:нейросет\w*|midjourney|ai|ии)\W+не\W+(?:использ\w*|нужн\w*|примен\w*))\b")
_REFERENCES = re.compile(r"@[a-z0-9_]+|https?://\S+|t\.me/\S+")


def ai_task_evidence(text: str) -> list[str]:
    text = _REFERENCES.sub(" ", text)
    if _NO_AI.search(text):
        return []
    return [match.group(0) for pattern in AI_TASK_PATTERNS if (match := pattern.search(text))]
