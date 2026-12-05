"""LeadJam — точка входа.

Запуск: python main.py (или через Docker, см. README).
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
from datetime import datetime, timezone

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatType
from aiogram.types import Message

from app.bot.handlers import admin as admin_handlers
from app.bot.handlers import common as common_handlers
from app.bot.middlewares.access import AccessMiddleware, ThrottlingMiddleware
from app.bot.runtime import Runtime
from app.classifier.ai import AIClassifier
from app.classifier.hybrid import HybridClassifier
from app.classifier.rules import RuleBasedClassifier
from app.config.channels import load_channels
from app.config.settings import BASE_DIR, Settings, get_settings
from app.database.repository import Repository
from app.database.session import dispose_engine, init_engine, session_scope
from app.services.maintenance import heartbeat_loop, retention_loop
from app.services.monitoring import MonitoringService
from app.telegram.client import RateLimiter
from app.telegram.forwarding import ForwardingClient
from app.utils.logging import setup_logging

logger = logging.getLogger("leadjam")


async def sync_channels(settings: Settings) -> list:
    """Переносит channels.yaml в базу; YAML остаётся источником правды."""
    channels = load_channels(settings.channels_config_path)
    async with session_scope() as session:
        repo = Repository(session)
        for cfg in channels:
            await repo.upsert_channel(
                username=cfg.normalized_username,
                title=cfg.title,
                enabled=cfg.enabled,
                priority=cfg.priority,
                telegram_chat_id=cfg.channel_id,
                status=cfg.status.value,
            )
        await repo.log_event(
            level="INFO",
            event="startup",
            detail=f"{len(channels)} channel(s) loaded",
        )
    return channels


def build_classifier(settings: Settings) -> tuple[RuleBasedClassifier, HybridClassifier]:
    rules = RuleBasedClassifier(
        forward_threshold=settings.forward_threshold,
        review_threshold=settings.review_threshold,
    )
    ai = AIClassifier(
        api_key=settings.ai_api_key,
        base_url=settings.ai_base_url,
        model=settings.ai_model,
    )
    hybrid = HybridClassifier(
        rules,
        ai,
        ai_enabled=settings.ai_classification_enabled,
        forward_threshold=settings.forward_threshold,
        review_threshold=settings.review_threshold,
    )
    if settings.ai_classification_enabled and not ai.available:
        logger.warning(
            "AI_CLASSIFICATION_ENABLED=true, но AI_API_KEY не задан — "
            "работаем только на правилах"
        )
    return rules, hybrid


def build_channel_router(monitor: MonitoringService) -> Router:
    """Роутер постов каналов. Отделён от команд, чтобы не пересекаться."""
    router = Router(name="channels")

    @router.channel_post()
    async def on_channel_post(message: Message) -> None:
        try:
            await monitor.handle_channel_post(message)
        except Exception:  # noqa: BLE001 - один плохой пост не роняет бота
            logger.exception(
                "failed to process post %s from chat %s",
                message.message_id,
                message.chat.id,
            )

    @router.edited_channel_post()
    async def on_edited_post(message: Message) -> None:
        # Редактирование уже обработанного поста повторной пересылки не даёт:
        # (channel_id, message_id) уже есть в базе.
        await on_channel_post(message)

    @router.my_chat_member(F.chat.type.in_({ChatType.CHANNEL}))
    async def on_membership_change(event) -> None:
        status = event.new_chat_member.status
        username = f"@{event.chat.username}" if event.chat.username else str(event.chat.id)
        logger.info("bot membership in %s changed to %s", username, status)
        if status in {"left", "kicked"}:
            await monitor.report_source_unavailable(
                username, f"Bot lost access to channel (status={status})."
            )

    return router


async def notify_admin_factory(bot: Bot, settings: Settings):
    limiter = RateLimiter()

    async def notify(text: str) -> None:
        """Технические уведомления идут ТОЛЬКО в админ-чат, не дизайнерам."""
        chat_id = settings.admin_chat_id
        if chat_id is None:
            logger.warning("ADMIN_CHAT_ID is not set; admin alert suppressed: %s", text)
            return
        try:
            await limiter.acquire()
            await bot.send_message(chat_id=chat_id, text=text)
        except Exception:  # noqa: BLE001
            logger.exception("failed to deliver admin notification")

    return notify


async def run() -> None:
    settings = get_settings()
    setup_logging(settings.log_level, secrets=(settings.bot_token, settings.telegram_api_hash, settings.ai_api_key, settings.telegram_session_string))
    logger.info("LeadJam starting; configuration: %s", settings.safe_dump())
    bot = None
    tasks = []
    stop_event = asyncio.Event()
    try:
        await init_engine(settings.database_url)
        channels = await sync_channels(settings)
        bot = Bot(token=settings.bot_token, default=DefaultBotProperties(parse_mode=None))
        me = await bot.get_me()
        logger.info("authorised as @%s", me.username)
        # Fail before starting the reader when the destination is unavailable.
        await bot.get_chat(settings.target_chat_id)
        rules, classifier = build_classifier(settings)
        forwarder = ForwardingClient(
            bot, target_chat_id=settings.target_chat_id,
            topic_map=dict(settings.topic_map), send_header=settings.send_header_card,
            source_mode=settings.source_mode,
        )
        monitor = MonitoringService(
            settings=settings, classifier=classifier, forwarder=forwarder,
            channels=channels, admin_notifier=await notify_admin_factory(bot, settings),
        )
        runtime = Runtime(
            settings=settings, bot=bot, classifier=classifier, rules=rules,
            forwarder=forwarder, channels=channels,
            started_at=datetime.now(tz=timezone.utc), monitor=monitor,
        )
        async with session_scope() as session:
            overrides = await Repository(session).get_filters()
        runtime.apply_thresholds(
            forward=int(overrides.get("forward_threshold", settings.forward_threshold)),
            review=int(overrides.get("review_threshold", settings.review_threshold)),
        )
        for category in settings.topic_map:
            saved = overrides.get(f"topic:{settings.target_chat_id}:{category.value}")
            if saved and forwarder.topic_for(category) is None:
                forwarder.set_topic(category, int(saved))

        dispatcher = Dispatcher()
        dispatcher["runtime"] = runtime
        dispatcher.message.middleware(AccessMiddleware(settings))
        dispatcher.message.middleware(ThrottlingMiddleware(interval=1.0))
        if settings.source_mode == "bot":
            dispatcher.include_router(build_channel_router(monitor))
        dispatcher.include_router(admin_handlers.router)
        dispatcher.include_router(common_handlers.router)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except NotImplementedError:
                signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop_event.set))

        # Preserve queued updates across restarts.
        await bot.delete_webhook(drop_pending_updates=False)
        tasks.append(asyncio.create_task(dispatcher.start_polling(
            bot, allowed_updates=dispatcher.resolve_used_update_types(),
            handle_signals=False, handle_as_tasks=False, close_bot_session=False,
        ), name="polling"))
        if settings.source_mode == "account":
            from app.telegram.account_reader import AccountReader
            reader = AccountReader(settings, monitor)
            tasks.append(asyncio.create_task(reader.run(stop_event), name="account-reader"))
        tasks.extend([
            asyncio.create_task(retention_loop(settings, stop_event), name="retention"),
            asyncio.create_task(heartbeat_loop(settings, stop_event), name="heartbeat"),
            asyncio.create_task(stop_event.wait(), name="stop-signal"),
        ])
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if not task.cancelled() and task.exception():
                raise task.exception()
    finally:
        stop_event.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if bot:
            await bot.session.close()
        await dispose_engine()
        settings.health_file.unlink(missing_ok=True)
        logger.info("LeadJam stopped cleanly")


def main() -> int:
    os.chdir(BASE_DIR)
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        from pydantic import ValidationError
        if isinstance(exc, ValidationError):
            print("Ошибка конфигурации. Запустите python setup.py. Поля:", file=sys.stderr)
            for error in exc.errors(include_input=False, include_context=False):
                print("  " + ".".join(map(str, error["loc"])) + ": " + error["type"], file=sys.stderr)
        else:
            logging.getLogger("leadjam").exception("fatal error")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
