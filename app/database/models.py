"""Схема базы данных.

Принцип минимизации данных: мы храним базу ОБЪЯВЛЕНИЙ, а не базу заказчиков.
Контакты, если они есть внутри текста поста, остаются частью текста и не
выносятся в отдельные поля/таблицы. Старые записи удаляются по
MESSAGE_RETENTION_DAYS.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(tz=timezone.utc)


class Base(DeclarativeBase):
    pass


class Channel(Base):
    __tablename__ = "channels"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    title: Mapped[str | None] = mapped_column(String(255))
    telegram_chat_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(32), default="WAITING_FOR_ACCESS")
    priority: Mapped[int] = mapped_column(Integer, default=3)
    last_processed_message_id: Mapped[int | None] = mapped_column(BigInteger)
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )

    messages: Mapped[list["Message"]] = relationship(back_populates="channel")


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint(
            "channel_id", "telegram_message_id", name="uq_message_per_channel"
        ),
        Index("ix_messages_content_hash", "content_hash"),
        Index("ix_messages_posted_at", "posted_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    channel_id: Mapped[int] = mapped_column(ForeignKey("channels.id"), index=True)
    telegram_message_id: Mapped[int] = mapped_column(BigInteger)
    text: Mapped[str | None] = mapped_column(Text)
    normalized_text: Mapped[str | None] = mapped_column(Text)
    media_type: Mapped[str | None] = mapped_column(String(32))
    posted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    content_hash: Mapped[str] = mapped_column(String(64))
    #: received | too_old | rejected | duplicate | review | forwarded | error
    status: Mapped[str] = mapped_column(String(32), default="received", index=True)
    duplicate_of_id: Mapped[int | None] = mapped_column(ForeignKey("messages.id"))
    protected_content: Mapped[bool] = mapped_column(Boolean, default=False)

    channel: Mapped[Channel] = relationship(back_populates="messages")
    classification: Mapped["Classification | None"] = relationship(
        back_populates="message", uselist=False, cascade="all, delete-orphan"
    )
    forwards: Mapped[list["Forward"]] = relationship(
        back_populates="message", cascade="all, delete-orphan"
    )


class Classification(Base):
    __tablename__ = "classified_messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[int] = mapped_column(
        ForeignKey("messages.id"), unique=True, index=True
    )
    intent: Mapped[str] = mapped_column(String(32))
    category: Mapped[str] = mapped_column(String(32), index=True)
    project_type: Mapped[str] = mapped_column(String(32))
    score: Mapped[int] = mapped_column(Integer, index=True)
    decision: Mapped[str] = mapped_column(String(16), index=True)
    matched_keywords: Mapped[str | None] = mapped_column(Text)
    negative_keywords: Mapped[str | None] = mapped_column(Text)
    explanation: Mapped[str | None] = mapped_column(Text)
    classifier: Mapped[str] = mapped_column(String(32), default="rules")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )

    message: Mapped[Message] = relationship(back_populates="classification")


class Forward(Base):
    __tablename__ = "forwarded_messages"
    __table_args__ = (
        UniqueConstraint("message_id", "target_chat_id", name="uq_forward_once"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("messages.id"), index=True)
    target_chat_id: Mapped[int] = mapped_column(BigInteger)
    target_topic_id: Mapped[int | None] = mapped_column(BigInteger)
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger)
    #: sent | failed | skipped_protected
    status: Mapped[str] = mapped_column(String(32), default="sent")
    error: Mapped[str | None] = mapped_column(String(500))
    forwarded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )

    message: Mapped[Message] = relationship(back_populates="forwards")


class FilterOverride(Base):
    """Настройки фильтрации, изменённые админом в рантайме (/set_score)."""

    __tablename__ = "filters"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True)
    value: Mapped[str] = mapped_column(String(255))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class BotUser(Base):
    """Минимум о тех, кто общается с ботом: нужен только для прав и аудита."""

    __tablename__ = "bot_users"

    id: Mapped[int] = mapped_column(primary_key=True)
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class SystemLog(Base):
    """Технические события, которые нужно уметь показать в /logs."""

    __tablename__ = "system_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    level: Mapped[str] = mapped_column(String(16), index=True)
    event: Mapped[str] = mapped_column(String(64), index=True)
    detail: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )


class DailyStat(Base):
    """Денормализованная дневная статистика — чтобы /stats не сканировал всё."""

    __tablename__ = "daily_stats"
    __table_args__ = (
        UniqueConstraint("day", "channel_id", name="uq_daily_stat"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    day: Mapped[str] = mapped_column(String(10), index=True)  # YYYY-MM-DD в TZ
    channel_id: Mapped[int | None] = mapped_column(ForeignKey("channels.id"))
    received: Mapped[int] = mapped_column(Integer, default=0)
    too_old: Mapped[int] = mapped_column(Integer, default=0)
    relevant: Mapped[int] = mapped_column(Integer, default=0)
    forwarded: Mapped[int] = mapped_column(Integer, default=0)
    duplicates: Mapped[int] = mapped_column(Integer, default=0)
    review: Mapped[int] = mapped_column(Integer, default=0)
    rejected: Mapped[int] = mapped_column(Integer, default=0)
    score_sum: Mapped[float] = mapped_column(Float, default=0.0)
