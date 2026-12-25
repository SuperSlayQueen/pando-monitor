"""Настройка логирования.

Секреты не логируются: фильтр вырезает bot token из любых сообщений,
даже если он случайно попал в текст исключения от библиотеки.
"""

from __future__ import annotations

import logging
import re
import sys

_TOKEN_RE = re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{30,}\b")


class SecretFormatter(logging.Formatter):
    """Redact the fully formatted output, including exception tracebacks."""
    def __init__(self, *args, secrets=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.secrets = tuple(value for value in secrets if value)

    def format(self, record):
        text = _TOKEN_RE.sub("<BOT_TOKEN>", super().format(record))
        for secret in self.secrets:
            text = text.replace(secret, "<SECRET>")
        return text


class SecretFilter(logging.Filter):
    """Маскирует Telegram bot token в сообщениях и аргументах."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = _TOKEN_RE.sub("<BOT_TOKEN>", record.getMessage())
        record.args = ()
        return True


def setup_logging(level: str = "INFO", *, secrets=()) -> None:
    handler = logging.StreamHandler(stream=sys.stdout)
    handler.setFormatter(
        SecretFormatter(
            "%(asctime)s %(levelname)-8s %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
            secrets=secrets,
        )
    )
    handler.addFilter(SecretFilter())

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())

    # Библиотеки не должны шуметь на INFO.
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    logging.getLogger("aiosqlite").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
