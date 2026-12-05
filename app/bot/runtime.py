"""Разделяемое состояние приложения, доступное хендлерам через DI aiogram."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from aiogram import Bot

from app.classifier.base import BaseClassifier
from app.classifier.hybrid import HybridClassifier
from app.classifier.rules import RuleBasedClassifier
from app.config.channels import ChannelConfig
from app.config.settings import Settings
from app.telegram.forwarding import ForwardingClient


@dataclass
class Runtime:
    settings: Settings
    bot: Bot
    classifier: BaseClassifier
    rules: RuleBasedClassifier
    forwarder: ForwardingClient
    channels: list[ChannelConfig]
    started_at: datetime
    monitor: object | None = field(default=None)

    @property
    def ai_active(self) -> bool:
        return isinstance(self.classifier, HybridClassifier) and self.classifier.ai_active

    @property
    def forward_threshold(self) -> int:
        return self.rules.forward_threshold

    @property
    def review_threshold(self) -> int:
        return self.rules.review_threshold

    def apply_thresholds(self, *, forward: int, review: int) -> None:
        self.rules.forward_threshold = forward
        self.rules.review_threshold = review
        if isinstance(self.classifier, HybridClassifier):
            self.classifier.forward_threshold = forward
            self.classifier.review_threshold = review

    def reload_monitor_channels(self) -> None:
        """После правки списка источников обновляем карту в мониторинге."""
        monitor = self.monitor
        if monitor is not None and hasattr(monitor, "_channels"):
            monitor._channels = {  # noqa: SLF001 - внутренняя синхронизация
                c.normalized_username: c for c in self.channels
            }
