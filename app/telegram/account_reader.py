"""Read selected public channels with an explicitly authorised Telegram account.

No joins, invitations, outgoing account messages or media downloads. Each scan
covers the last 24 hours; committed posts are skipped using persistent DB IDs.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta, timezone

from telethon import TelegramClient, errors, types, utils
from telethon.sessions import StringSession

from app.config.channels import load_channels
from app.database.repository import Repository
from app.database.models import utcnow
from app.database.session import session_scope
from app.telegram.channel_parser import ParsedPost
from app.utils.text import content_hash, normalize_for_hash

logger = logging.getLogger(__name__)


def make_client(settings):
    if not settings.telegram_api_id or not settings.telegram_api_hash:
        raise ValueError("Заполните TELEGRAM_API_ID и TELEGRAM_API_HASH, затем запустите python setup.py")
    if settings.telegram_session_string:
        session = StringSession(settings.telegram_session_string)
    else:
        settings.telegram_session.parent.mkdir(parents=True, exist_ok=True)
        session = str(settings.telegram_session)
    return TelegramClient(
        session, settings.telegram_api_id,
        settings.telegram_api_hash, receive_updates=False,
        flood_sleep_threshold=0, request_retries=2, connection_retries=3,
    )


def parse_account_post(entity, message) -> ParsedPost:
    text = (message.message or "").strip()
    date = message.date
    if date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    return ParsedPost(
        chat_id=utils.get_peer_id(entity), chat_username=entity.username,
        chat_title=entity.title, message_id=message.id, text=text,
        media_type="media" if message.media else None,
        posted_at=date.astimezone(timezone.utc), content_hash=content_hash(text),
        normalized_text=normalize_for_hash(text),
        protected_content=bool(getattr(entity, "noforwards", False) or getattr(message, "noforwards", False)),
    )


async def wait_or_stop(stop, seconds):
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        pass


class AccountReader:
    def __init__(self, settings, monitor, client=None):
        self.settings = settings
        self.monitor = monitor
        self.client = client if client is not None else make_client(settings)
        self.entities = {}

    async def run(self, stop):
        try:
            await self.client.connect()
            if not await self.client.is_user_authorized():
                raise RuntimeError("Аккаунт не авторизован. Выполните python setup.py в терминале.")
            if (await self.client.get_me()).bot:
                raise RuntimeError("Для режима account нужна сессия пользователя, а не бота.")
            while not stop.is_set():
                # Re-read config so /add_channel and /disable_channel take effect.
                for cfg in load_channels(self.settings.channels_config_path):
                    if stop.is_set():
                        break
                    if not cfg.enabled:
                        continue
                    try:
                        await self.poll_channel(cfg)
                    except errors.FloodWaitError as exc:
                        logger.warning("Telegram requests a pause of %s seconds", exc.seconds)
                        await wait_or_stop(stop, exc.seconds + 1)
                        break
                    except (errors.AuthKeyError, errors.UnauthorizedError):
                        raise
                    except (errors.ChannelPrivateError, errors.UsernameInvalidError,
                            errors.UsernameNotOccupiedError, ValueError) as exc:
                        self.entities.pop(cfg.normalized_username, None)
                        async with session_scope() as session:
                            repo = Repository(session)
                            row = await repo.get_channel_by_username(cfg.normalized_username)
                            if row:
                                await repo.mark_channel_error(row.id, type(exc).__name__)
                        await self.monitor.report_source_unavailable(cfg.normalized_username, type(exc).__name__)
                    except Exception:
                        # Cursor stays put. Retry this source on the next cycle.
                        logger.exception("source processing failed: %s", cfg.normalized_username)
                    await wait_or_stop(stop, self.settings.source_request_interval)
                await wait_or_stop(stop, self.settings.source_poll_interval)
        finally:
            await self.client.disconnect()

    async def poll_channel(self, cfg):
        key = cfg.normalized_username
        entity = self.entities.get(key)
        if entity is None:
            entity = await self.client.get_entity(key)
            if not isinstance(entity, types.Channel) or not entity.broadcast or not entity.username:
                raise ValueError("Source must be a public broadcast channel")
            self.entities[key] = entity
        # Refresh protection metadata each cycle, including changes by the owner.
        else:
            entity = await self.client.get_entity(entity)
            self.entities[key] = entity
        cursor_key = f"reader_cursor:{entity.id}"
        cutoff = utcnow() - timedelta(hours=self.settings.source_lookback_hours)
        async with session_scope() as session:
            repo = Repository(session)
            row = await repo.get_channel_by_username(key)
            if row is None or not row.enabled:
                return
            row.telegram_chat_id = utils.get_peer_id(entity)
            row.title = entity.title
            processed = await repo.processed_message_ids(row.id, since=cutoff)
            # Retain the old high-water mark for diagnostics only. It must not
            # exclude yesterday's unread posts when upgrading from the old mode.
            cursor = int((await repo.get_filters()).get(cursor_key, "0"))
        checked = 0
        handled = 0
        async for message in self.client.iter_messages(
            entity, limit=None, wait_time=self.settings.source_request_interval,
        ):
            posted_at = getattr(message, "date", None)
            if posted_at is None:
                continue
            if posted_at.tzinfo is None:
                posted_at = posted_at.replace(tzinfo=timezone.utc)
            # Telegram returns newest first. Stop at the time boundary, not at
            # an arbitrary number of posts, so busy sources do not starve older orders.
            if posted_at < cutoff:
                break
            cursor = max(cursor, message.id)
            checked += 1
            if not isinstance(message, types.Message) or message.id in processed:
                continue
            await self.monitor.handle_post(parse_account_post(entity, message))
            # handle_post has committed. Failed deliveries raise and remain unread.
            processed.add(message.id)
            handled += 1
        async with session_scope() as session:
            repo = Repository(session)
            await repo.set_filter(cursor_key, str(cursor))
            await repo.set_filter(f"reader_checked:{entity.id}", utcnow().isoformat())
            row = await repo.get_channel_by_username(key)
            if row and row.enabled:
                row.status = "CONNECTED"
                row.last_error = None
        logger.info("checked %s: last %sh, %d posts, %d new to process", key,
                    self.settings.source_lookback_hours, checked, handled)
