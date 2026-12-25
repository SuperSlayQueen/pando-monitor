"""Репозиторий: весь SQL живёт здесь, сервисы работают с методами."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.classifier.models import ClassificationResult
from app.database.models import (
    BotUser,
    Channel,
    Classification,
    DailyStat,
    FilterOverride,
    Forward,
    Message,
    SystemLog,
    utcnow,
)


class Repository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # -- channels ----------------------------------------------------------

    async def upsert_channel(
        self,
        *,
        username: str,
        title: str | None,
        enabled: bool,
        priority: int,
        telegram_chat_id: int | None = None,
        status: str | None = None,
    ) -> Channel:
        channel = await self.get_channel_by_username(username)
        if channel is None:
            channel = Channel(username=username)
            self.session.add(channel)
        channel.title = title or channel.title
        channel.enabled = enabled
        channel.priority = priority
        if telegram_chat_id is not None:
            channel.telegram_chat_id = telegram_chat_id
        if status is not None:
            channel.status = status
        await self.session.flush()
        return channel

    async def get_channel_by_username(self, username: str) -> Channel | None:
        stmt = select(Channel).where(Channel.username == username.lower())
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def get_channel_by_chat_id(self, chat_id: int) -> Channel | None:
        stmt = select(Channel).where(Channel.telegram_chat_id == chat_id)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_channels(self) -> list[Channel]:
        stmt = select(Channel).order_by(Channel.priority, Channel.username)
        return list((await self.session.execute(stmt)).scalars())

    async def set_channel_enabled(self, username: str, enabled: bool) -> bool:
        channel = await self.get_channel_by_username(username)
        if channel is None:
            return False
        channel.enabled = enabled
        channel.status = "DISABLED" if not enabled else (
            "CONNECTED" if channel.telegram_chat_id else "WAITING_FOR_ACCESS"
        )
        return True

    async def delete_channel(self, username: str) -> bool:
        channel = await self.get_channel_by_username(username)
        if channel is None:
            return False
        # Keep audit history and foreign keys intact; YAML removal excludes it
        # from the monitoring allowlist. Re-adding restores the same source.
        channel.enabled = False
        channel.status = "DISABLED"
        return True

    async def mark_channel_error(self, channel_id: int, error: str) -> None:
        await self.session.execute(
            update(Channel)
            .where(Channel.id == channel_id)
            .values(status="UNAVAILABLE", last_error=error[:500])
        )

    async def touch_channel(
        self, channel_id: int, *, message_id: int, posted_at: datetime
    ) -> None:
        await self.session.execute(
            update(Channel)
            .where(Channel.id == channel_id)
            .values(
                last_processed_message_id=message_id,
                last_message_at=posted_at,
                status="CONNECTED",
                last_error=None,
            )
        )

    # -- messages ----------------------------------------------------------

    async def message_exists(self, channel_id: int, telegram_message_id: int) -> bool:
        stmt = select(Message.id).where(
            Message.channel_id == channel_id,
            Message.telegram_message_id == telegram_message_id,
        )
        return (await self.session.execute(stmt)).first() is not None

    async def add_message(self, message: Message) -> Message:
        self.session.add(message)
        await self.session.flush()
        return message

    async def processed_message_ids(self, channel_id: int, *, since: datetime) -> set[int]:
        """Posts already committed by the pipeline in the scanned time window."""
        stmt = select(Message.telegram_message_id).where(
            Message.channel_id == channel_id, Message.posted_at >= since,
        )
        return set((await self.session.execute(stmt)).scalars())

    async def find_duplicate_candidates(
        self, *, content_hash: str, since_days: int, exclude_id: int | None = None
    ) -> list[Message]:
        """Кандидаты на дубль: точный хэш ИЛИ недавние сообщения для fuzzy."""
        since = utcnow() - timedelta(days=since_days)
        exact_stmt = select(Message).where(
            Message.posted_at >= since, Message.duplicate_of_id.is_(None),
            Message.content_hash == content_hash,
        )
        if exclude_id is not None:
            exact_stmt = exact_stmt.where(Message.id != exclude_id)
        exact = list((await self.session.execute(exact_stmt.limit(1))).scalars())
        stmt = (
            select(Message)
            .where(Message.posted_at >= since, Message.duplicate_of_id.is_(None))
            .order_by(Message.posted_at.desc())
            .limit(500)
        )
        if exclude_id is not None:
            stmt = stmt.where(Message.id != exclude_id)
        rows = list((await self.session.execute(stmt)).scalars())
        exact_ids = {m.id for m in exact}
        return exact + [m for m in rows if m.id not in exact_ids]

    async def mark_duplicate(self, message: Message, original_id: int) -> None:
        message.status = "duplicate"
        message.duplicate_of_id = original_id

    async def set_status(self, message: Message, status: str) -> None:
        message.status = status

    async def recent_messages(self, limit: int = 10) -> list[Message]:
        stmt = (
            select(Message)
            .options(
                selectinload(Message.classification), selectinload(Message.channel)
            )
            .order_by(Message.received_at.desc())
            .limit(limit)
        )
        return list((await self.session.execute(stmt)).scalars())

    # -- classification ----------------------------------------------------

    async def save_classification(
        self, message_id: int, result: ClassificationResult
    ) -> Classification:
        row = Classification(
            message_id=message_id,
            intent=result.intent.value,
            category=result.category.value,
            project_type=result.project_type.value,
            score=result.score,
            decision=result.decision.value,
            matched_keywords=json.dumps(result.matched_keywords, ensure_ascii=False),
            negative_keywords=json.dumps(result.negative_keywords, ensure_ascii=False),
            explanation=result.explain(),
            classifier=result.classifier,
        )
        self.session.add(row)
        await self.session.flush()
        return row

    # -- forwards ----------------------------------------------------------

    async def already_forwarded(self, message_id: int, target_chat_id: int) -> bool:
        stmt = select(Forward.id).where(
            Forward.message_id == message_id,
            Forward.target_chat_id == target_chat_id,
            Forward.status == "sent",
        )
        return (await self.session.execute(stmt)).first() is not None

    async def add_forward(self, forward: Forward) -> Forward:
        self.session.add(forward)
        await self.session.flush()
        return forward

    # -- stats -------------------------------------------------------------

    async def bump_stat(
        self, *, day: str, channel_id: int | None, field: str, amount: int = 1
    ) -> None:
        stmt = select(DailyStat).where(
            DailyStat.day == day, DailyStat.channel_id == channel_id
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        if row is None:
            row = DailyStat(day=day, channel_id=channel_id)
            self.session.add(row)
            await self.session.flush()
        setattr(row, field, getattr(row, field) + amount)

    async def stats_for_days(self, days: list[str]) -> list[DailyStat]:
        stmt = select(DailyStat).where(DailyStat.day.in_(days))
        return list((await self.session.execute(stmt)).scalars())

    async def count_channels_by_status(self) -> dict[str, int]:
        stmt = select(Channel.status, func.count()).group_by(Channel.status)
        return {row[0]: row[1] for row in (await self.session.execute(stmt)).all()}

    async def last_message_time(self) -> datetime | None:
        stmt = select(func.max(Message.received_at))
        return (await self.session.execute(stmt)).scalar_one_or_none()

    # -- users / logs ------------------------------------------------------

    async def touch_user(self, telegram_user_id: int, is_admin: bool) -> None:
        stmt = select(BotUser).where(BotUser.telegram_user_id == telegram_user_id)
        user = (await self.session.execute(stmt)).scalar_one_or_none()
        if user is None:
            self.session.add(
                BotUser(telegram_user_id=telegram_user_id, is_admin=is_admin)
            )
        else:
            user.is_admin = is_admin
            user.last_seen_at = utcnow()

    async def log_event(
        self, *, level: str, event: str, detail: str | None = None
    ) -> None:
        self.session.add(
            SystemLog(level=level, event=event, detail=(detail or "")[:4000] or None)
        )

    async def recent_logs(self, limit: int = 20) -> list[SystemLog]:
        stmt = select(SystemLog).order_by(SystemLog.created_at.desc()).limit(limit)
        return list((await self.session.execute(stmt)).scalars())

    # -- filters -----------------------------------------------------------

    async def set_filter(self, key: str, value: str) -> None:
        stmt = select(FilterOverride).where(FilterOverride.key == key)
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        if row is None:
            self.session.add(FilterOverride(key=key, value=value))
        else:
            row.value = value

    async def get_filters(self) -> dict[str, str]:
        rows = (await self.session.execute(select(FilterOverride))).scalars()
        return {r.key: r.value for r in rows}

    # -- retention ---------------------------------------------------------

    async def purge_old(self, retention_days: int) -> int:
        """Удаляет старые сообщения вместе с классификацией и пересылками."""
        cutoff = utcnow() - timedelta(days=retention_days)
        ids = list(
            (
                await self.session.execute(
                    select(Message.id).where(Message.received_at < cutoff).limit(5000)
                )
            ).scalars()
        )
        await self.session.execute(
            delete(Classification).where(Classification.message_id.in_(ids))
        )
        await self.session.execute(delete(Forward).where(Forward.message_id.in_(ids)))
        await self.session.execute(
            update(Message)
            .where(Message.duplicate_of_id.in_(ids))
            .values(duplicate_of_id=None)
        )
        await self.session.execute(delete(Message).where(Message.id.in_(ids)))
        await self.session.execute(
            delete(SystemLog).where(SystemLog.created_at < cutoff)
        )
        await self.session.execute(delete(DailyStat).where(DailyStat.day < cutoff.date().isoformat()))
        return len(ids)


def day_key(moment: datetime, tz: timezone | object) -> str:
    """YYYY-MM-DD в отображаемой таймзоне (в БД всё хранится в UTC)."""
    local = moment.astimezone(tz)  # type: ignore[arg-type]
    return local.date().isoformat()


def days_back(today: date, count: int) -> list[str]:
    return [(today - timedelta(days=i)).isoformat() for i in range(count)]
