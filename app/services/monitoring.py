"""Пайплайн обработки нового поста канала.

SOURCE VALIDATION -> TEXT EXTRACTION -> AGE CHECK -> BASIC FILTER ->
CLASSIFIER -> PROJECT CHECK -> DEDUPLICATION -> SCORE -> FORWARD -> TOPIC

Идемпотентность: каждое сообщение однозначно определяется парой
(channel_id, telegram_message_id) с UNIQUE-констрейнтом, а факт пересылки —
записью в forwarded_messages. Перезапуск контейнера не создаёт дублей.
"""

from __future__ import annotations

import logging
import asyncio
from dataclasses import replace
from datetime import timedelta

from aiogram.types import Message as TgMessage

from app.classifier.base import BaseClassifier, MessageContext
from app.classifier.models import Category, Decision
from app.config.channels import ACCESS_HELP, ChannelConfig
from app.config.settings import Settings
from app.database.models import Forward, Message, utcnow
from app.database.repository import Repository, day_key
from app.database.session import session_scope
from app.deduplication.service import DeduplicationService
from app.telegram.channel_parser import ParsedPost, parse_post
from app.telegram.forwarding import ForwardingClient

logger = logging.getLogger(__name__)

#: Минимальная длина текста, ниже которой пост даже не классифицируется.
MIN_TEXT_LENGTH = 25


class MonitoringService:
    def __init__(
        self,
        *,
        settings: Settings,
        classifier: BaseClassifier,
        forwarder: ForwardingClient,
        channels: list[ChannelConfig],
        admin_notifier=None,
    ) -> None:
        self._settings = settings
        self._classifier = classifier
        self._forwarder = forwarder
        self._channels = {c.normalized_username: c for c in channels}
        self._notify_admin = admin_notifier
        self._known_unavailable: set[str] = set()
        self._lock = asyncio.Lock()

    # -- entry point -------------------------------------------------------

    async def handle_channel_post(self, tg_message: TgMessage) -> None:
        """Единственная точка входа для постов из каналов-источников."""
        post = parse_post(tg_message)

        await self.handle_post(post)

    async def handle_post(self, post: ParsedPost) -> None:
        # Serialize writes and duplicate checks, including posts from different channels.
        async with self._lock:
            await self._handle_post(post)

    async def _handle_post(self, post: ParsedPost) -> None:

        async with session_scope() as session:
            repo = Repository(session)
            channel = await self._resolve_channel(repo, post)
            if channel is None:
                return

            # --- AGE CHECK: до классификации и до любого AI ----------------
            age_limit = utcnow() - timedelta(days=self._settings.max_message_age_days)
            if post.posted_at < age_limit:
                logger.info(
                    "message %s/%s is older than %d days -> IGNORE",
                    post.username_key,
                    post.message_id,
                    self._settings.max_message_age_days,
                )
                await repo.bump_stat(
                    day=day_key(utcnow(), self._settings.tz),
                    channel_id=channel.id,
                    field="too_old",
                )
                return

            # --- идемпотентность -----------------------------------------
            if await repo.message_exists(channel.id, post.message_id):
                logger.debug(
                    "message %s/%s already processed", post.username_key, post.message_id
                )
                return

            day = day_key(utcnow(), self._settings.tz)
            await repo.bump_stat(day=day, channel_id=channel.id, field="received")
            await repo.touch_channel(
                channel.id, message_id=post.message_id, posted_at=post.posted_at
            )

            message = await repo.add_message(
                Message(
                    channel_id=channel.id,
                    telegram_message_id=post.message_id,
                    text=post.text or None,
                    normalized_text=post.normalized_text or None,
                    media_type=post.media_type,
                    posted_at=post.posted_at,
                    content_hash=post.content_hash,
                    status="received",
                    protected_content=post.protected_content,
                )
            )

            # --- BASIC FILTER ---------------------------------------------
            if len(post.text) < MIN_TEXT_LENGTH:
                await repo.set_status(message, "rejected")
                await repo.bump_stat(day=day, channel_id=channel.id, field="rejected")
                logger.info(
                    "message %s/%s rejected: text too short",
                    post.username_key,
                    post.message_id,
                )
                return

            # --- CLASSIFIER -----------------------------------------------
            result = await self._classifier.classify(
                MessageContext(
                    text=post.text,
                    posted_at=post.posted_at,
                    channel_username=post.username_key,
                    has_media=post.media_type is not None,
                )
            )
            await repo.save_classification(message.id, result)
            logger.info(
                "classified %s/%s: decision=%s score=%d intent=%s category=%s",
                post.username_key,
                post.message_id,
                result.decision.value,
                result.score,
                result.intent.value,
                result.category.value,
            )

            if result.decision is Decision.IGNORE:
                await repo.set_status(message, "rejected")
                await repo.bump_stat(day=day, channel_id=channel.id, field="rejected")
                return

            await repo.bump_stat(day=day, channel_id=channel.id, field="relevant")

            if result.decision is Decision.REVIEW:
                # MVP: REVIEW сохраняем в базу для анализа, но НЕ отправляем.
                await repo.set_status(message, "review")
                await repo.bump_stat(day=day, channel_id=channel.id, field="review")
                return

            # --- DEDUPLICATION --------------------------------------------
            dedup = DeduplicationService(
                repo,
                threshold=self._settings.duplicate_similarity_threshold,
                lookback_days=self._settings.duplicate_lookback_days,
            )
            verdict = await dedup.check(message)
            if verdict.is_duplicate and verdict.original_id is not None:
                await repo.mark_duplicate(message, verdict.original_id)
                await repo.bump_stat(day=day, channel_id=channel.id, field="duplicates")
                logger.info(
                    "message %s/%s is a duplicate of #%s (%s, ratio=%.2f) -> skip",
                    post.username_key,
                    post.message_id,
                    verdict.original_id,
                    verdict.method,
                    verdict.ratio,
                )
                return

            # --- FORWARD --------------------------------------------------
            await self._deliver(
                repo=repo,
                message=message,
                post=post,
                result=result,
                day=day,
                channel_id=channel.id,
            )

    # -- helpers -----------------------------------------------------------

    async def _resolve_channel(self, repo: Repository, post: ParsedPost):
        """SOURCE VALIDATION: пост обрабатывается, только если источник наш."""
        channel = None
        if post.username_key:
            channel = await repo.get_channel_by_username(post.username_key)
        if channel is None:
            channel = await repo.get_channel_by_chat_id(post.chat_id)

        if channel is None or channel.username not in self._channels:
            logger.info(
                "post from unknown chat %s (%s) ignored — add it to channels.yaml "
                "if this source should be monitored",
                post.chat_id,
                post.username_key or post.chat_title,
            )
            return None

        if not channel.enabled:
            logger.debug("channel %s is disabled, skipping", channel.username)
            return None

        if channel.telegram_chat_id is None:
            channel.telegram_chat_id = post.chat_id
            channel.status = "CONNECTED"
            logger.info(
                "channel %s connected, chat_id=%s", channel.username, post.chat_id
            )
        return channel

    async def _deliver(
        self, *, repo: Repository, message, post: ParsedPost, result, day: str, channel_id: int
    ) -> None:
        if await repo.already_forwarded(message.id, self._settings.target_chat_id):
            logger.info("message #%s already forwarded, skipping", message.id)
            return

        categories = [result.category]
        if self._settings.multi_category_mode == "multiple":
            categories = [
                Category(value)
                for value, _ in sorted(
                    result.category_scores.items(), key=lambda kv: -kv[1]
                )
            ] or [result.category]

        delivered = False
        for category in categories:
            single = result
            if category is not result.category:
                single = replace(result, category=category)

            outcome = await self._forwarder.deliver(
                from_chat_id=post.chat_id,
                message_id=post.message_id,
                result=single,
                source_label=post.username_key or post.chat_title,
                protected_content=post.protected_content,
                text=post.text,
                source_url=(f"https://t.me/{post.chat_username}/{post.message_id}" if post.chat_username else None),
                delivery_key=f"{post.chat_id}:{post.message_id}:{category.value}",
            )
            if outcome.status == "failed":
                # Roll back the post so the account reader retries without losing it.
                raise RuntimeError(f"Delivery failed: {outcome.error}")
            if outcome.status == "sent":
                delivered = True
            elif outcome.status == "skipped_protected":
                await repo.log_event(
                    level="INFO",
                    event="forward_skipped_protected",
                    detail=f"{post.username_key}/{post.message_id}: {outcome.error}",
                )
            else:
                await repo.log_event(
                    level="ERROR",
                    event="forward_failed",
                    detail=f"{post.username_key}/{post.message_id}: {outcome.error}",
                )

        if delivered:
            await repo.add_forward(Forward(
                message_id=message.id,
                target_chat_id=self._settings.target_chat_id,
                target_topic_id=outcome.topic_id if len(categories) == 1 else None,
                telegram_message_id=outcome.telegram_message_id,
                status="sent",
            ))
            await repo.set_status(message, "forwarded")
            await repo.bump_stat(day=day, channel_id=channel_id, field="forwarded")
            logger.info(
                "forwarded %s/%s to work chat (score=%d, category=%s)",
                post.username_key,
                post.message_id,
                result.score,
                result.category.value,
            )
        else:
            await repo.set_status(message, "skipped_protected")

    async def report_source_unavailable(self, username: str, reason: str) -> None:
        """Одноразовое уведомление админа о потере доступа к источнику."""
        async with session_scope() as session:
            repo = Repository(session)
            channel = await repo.get_channel_by_username(username)
            if channel:
                await repo.mark_channel_error(channel.id, reason)
        if username in self._known_unavailable or self._notify_admin is None:
            return
        self._known_unavailable.add(username)
        await self._notify_admin(
            f"\u26a0\ufe0f Source unavailable\n\n{username}\n\nReason:\n{reason}\n\n{ACCESS_HELP}"
        )
