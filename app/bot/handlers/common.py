"""Команды, доступные всем: /start, /help, /status, /channels, /stats, /recent, /test."""

from __future__ import annotations

import logging
from html import escape
from datetime import date, datetime, timezone

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from app.bot.runtime import Runtime
from app.classifier.base import MessageContext
from app.database.repository import Repository, day_key, days_back
from app.database.session import session_scope
from app.services.statistics import StatisticsService, format_uptime
from app.utils.text import truncate

logger = logging.getLogger(__name__)
router = Router(name="common")

HELP_TEXT = """<b>Pando</b> — мониторинг заказов для дизайнеров и AI-креаторов.

Бот читает подключённые Telegram-каналы и пересылает в рабочий чат только
заказы по графическому дизайну, брендингу, инфографике, презентациям и AI.
AI: генерация изображений и видео, вайбкодинг, AI-продукты и автоматизации.

<b>Команды</b>
/status — состояние бота и источников
/channels — список источников и их статус
/stats — статистика за сегодня / вчера / 7 дней
/recent — последние обработанные сообщения
/test &lt;текст&gt; — прогнать текст через классификатор
/whoami — ваши ID и ID текущего чата
/help — эта справка

<b>Команды администратора</b>
/add_channel @name — добавить источник
/remove_channel @name — удалить источник
/enable_channel @name, /disable_channel @name
/set_score forward=70 review=50 — пороги
/reclassify — переклассифицировать последние сообщения
/setup_topics — создать/показать ветки рабочего чата
/logs — последние технические события"""


@router.message(Command("start"))
async def cmd_start(message: Message, is_admin: bool) -> None:
    async with session_scope() as session:
        if message.from_user:
            await Repository(session).touch_user(message.from_user.id, is_admin)
    role = "администратор" if is_admin else "пользователь"
    await message.answer(
        f"Pando на связи. Ваша роль: {role}.\n\n{HELP_TEXT}", parse_mode="HTML"
    )


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(HELP_TEXT, parse_mode="HTML")


@router.message(Command("status"))
async def cmd_status(message: Message, is_admin: bool, runtime: Runtime) -> None:
    if not is_admin:
        await message.answer("Команда доступна только администратору.")
        return

    now = datetime.now(tz=timezone.utc)
    async with session_scope() as session:
        repo = Repository(session)
        stats_service = StatisticsService(repo, runtime.settings)
        today = await stats_service.today(now)
        connected, total = await stats_service.channel_health()
        last_message = await repo.last_message_time()
        channels = await repo.list_channels()

    by_category: dict[str, int] = {}
    tz = runtime.settings.tz
    last_msg_text = (
        (last_message.replace(tzinfo=timezone.utc) if last_message.tzinfo is None else last_message).astimezone(tz).strftime("%H:%M") if last_message else "—"
    )

    lines = [
        "\U0001f7e2 <b>Bot: ONLINE</b>",
        "",
        f"Uptime: {format_uptime(runtime.started_at, now)}",
        f"Sources: {connected}/{total}",
        "",
        f"Messages today: {today.received}",
        f"Relevant: {today.relevant}",
        f"Forwarded: {today.forwarded}",
        f"Duplicates: {today.duplicates}",
        f"Review: {today.review}",
        f"Rejected: {today.rejected}",
        f"Too old: {today.too_old}",
        "",
        f"Last message: {last_msg_text}",
        f"Classifier: {runtime.classifier.name}"
        + (" (AI on)" if runtime.ai_active else ""),
        f"Timezone: {runtime.settings.timezone}",
        f"Чтение: {runtime.settings.source_mode}",
    ]
    problem = [c for c in channels if c.enabled and c.status != "CONNECTED"]
    if problem:
        lines += ["", f"\u26a0\ufe0f Без доступа: {len(problem)} — см. /channels"]
    if by_category:
        lines.append("")
    await message.answer("\n".join(lines), parse_mode="HTML")


@router.message(Command("channels"))
async def cmd_channels(message: Message, is_admin: bool) -> None:
    if not is_admin:
        await message.answer("Команда доступна только администратору.")
        return

    icons = {
        "CONNECTED": "\u2705",
        "WAITING_FOR_ACCESS": "\u23f3",
        "UNAVAILABLE": "\u274c",
        "DISABLED": "\u26aa",
    }
    async with session_scope() as session:
        channels = await Repository(session).list_channels()

    if not channels:
        await message.answer("Источники не настроены. Проверьте channels.yaml.")
        return

    lines = ["<b>Источники</b>", ""]
    for channel in channels:
        icon = icons.get(channel.status, "\u2753")
        lines.append(f"{icon} {escape(channel.username)} — {channel.status} (p{channel.priority})")
        if channel.last_error:
            lines.append(f"    \u2514 {escape(truncate(channel.last_error, 90))}")
    lines += [
        "",
        "\u23f3 = подключение источника ещё не подтверждено.",
        "В режиме account источник проверяется через ваш Telegram-аккаунт.",
    ]
    await message.answer("\n".join(lines), parse_mode="HTML")


@router.message(Command("stats"))
async def cmd_stats(message: Message, is_admin: bool, runtime: Runtime) -> None:
    if not is_admin:
        await message.answer("Команда доступна только администратору.")
        return

    tz = runtime.settings.tz
    today_local: date = datetime.now(tz=timezone.utc).astimezone(tz).date()
    windows = {
        "Сегодня": days_back(today_local, 1),
        "Вчера": [days_back(today_local, 2)[1]],
        "7 дней": days_back(today_local, 7),
    }

    async with session_scope() as session:
        repo = Repository(session)
        service = StatisticsService(repo, runtime.settings)
        channels = {c.id: c.username for c in await repo.list_channels()}
        blocks = []
        for title, days in windows.items():
            stats = await service.for_days(days)
            blocks.append(
                f"<b>{title}</b>\n"
                f"received {stats.received} · relevant {stats.relevant} · "
                f"forwarded {stats.forwarded}\n"
                f"duplicates {stats.duplicates} · review {stats.review} · "
                f"rejected {stats.rejected}"
            )
        week = await service.for_days(windows["7 дней"])

    per_channel_lines = []
    for channel_id, values in sorted(
        week.per_channel.items(), key=lambda kv: -kv[1]["forwarded"]
    ):
        name = channels.get(channel_id, "—") if channel_id else "—"
        per_channel_lines.append(
            f"{name}: {values['received']} → {values['forwarded']} "
            f"(dup {values['duplicates']}, rej {values['rejected']})"
        )

    text = "\n\n".join(blocks)
    if per_channel_lines:
        text += "\n\n<b>По каналам за 7 дней</b>\n" + "\n".join(per_channel_lines)
    await message.answer(text, parse_mode="HTML")


@router.message(Command("recent"))
async def cmd_recent(message: Message, is_admin: bool) -> None:
    if not is_admin:
        await message.answer("Команда доступна только администратору.")
        return

    async with session_scope() as session:
        messages = await Repository(session).recent_messages(limit=10)

    if not messages:
        await message.answer("Пока ничего не обработано.")
        return

    lines = ["<b>Последние сообщения</b>", ""]
    for item in messages:
        cls = item.classification
        verdict = (
            f"{cls.decision} score={cls.score} {cls.category}" if cls else item.status
        )
        source = item.channel.username if item.channel else "—"
        lines.append(f"• {source} — {verdict}")
        lines.append(f"  {escape(truncate(item.text or '(без текста)', 110))}")
    await message.answer("\n".join(lines), parse_mode="HTML")


@router.message(Command("test"))
async def cmd_test(
    message: Message, command: CommandObject, is_admin: bool, runtime: Runtime
) -> None:
    if not is_admin:
        await message.answer("Команда доступна только администратору.")
        return
    if not command.args:
        await message.answer(
            "Использование: /test <текст объявления>\n"
            "Покажу решение классификатора и из чего сложился score."
        )
        return

    result = await runtime.classifier.classify(MessageContext(text=command.args))
    await message.answer(f"<pre>{escape(result.explain())}</pre>", parse_mode="HTML")


@router.message(Command("whoami"))
async def cmd_whoami(message: Message) -> None:
    await message.answer(
        f"Ваш ID: {message.from_user.id if message.from_user else '—'}\n"
        f"ID чата: {message.chat.id}\nID темы: {message.message_thread_id or '—'}"
    )
