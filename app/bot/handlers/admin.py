"""Команды администратора: управление источниками, порогами, топиками."""

from __future__ import annotations

import logging
import re
from html import escape

from aiogram import Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from app.bot.runtime import Runtime
from app.classifier.base import MessageContext
from app.classifier.models import Category
from app.config.channels import ACCESS_HELP, ChannelConfig, save_channels
from app.config.topics import TOPIC_ICON_IDS
from app.database.repository import Repository
from app.database.session import session_scope
from app.telegram.forwarding import CATEGORY_LABELS

logger = logging.getLogger(__name__)
router = Router(name="admin")

DENIED = "Команда доступна только администратору."


def _normalize(username: str) -> str:
    return "@" + username.strip().lstrip("@").lower()


@router.message(Command("add_channel"))
async def cmd_add_channel(
    message: Message, command: CommandObject, is_admin: bool, runtime: Runtime
) -> None:
    if not is_admin:
        await message.answer(DENIED)
        return
    if not command.args:
        await message.answer("Использование: /add_channel @channel_username")
        return

    username = _normalize(command.args.split()[0])
    if not re.fullmatch(r"@[a-z][a-z0-9_]{3,31}", username):
        await message.answer("Укажите username публичного канала, например @design_vacancy.")
        return
    async with session_scope() as session:
        repo = Repository(session)
        await repo.upsert_channel(
            username=username,
            title=None,
            enabled=True,
            priority=3,
            status="WAITING_FOR_ACCESS",
        )
    if username not in {c.normalized_username for c in runtime.channels}:
        runtime.channels.append(ChannelConfig(username=username))
    else:
        for cfg in runtime.channels:
            if cfg.normalized_username == username:
                cfg.enabled = True
    save_channels(runtime.settings.channels_config_path, runtime.channels)
    runtime.reload_monitor_channels()

    await message.answer(
        f"{username} добавлен как источник.\n\n"
        + ("Канал проверится в следующем цикле чтения через ваш аккаунт."
         if runtime.settings.source_mode == "account" else ACCESS_HELP)
    )


@router.message(Command("remove_channel"))
async def cmd_remove_channel(
    message: Message, command: CommandObject, is_admin: bool, runtime: Runtime
) -> None:
    if not is_admin:
        await message.answer(DENIED)
        return
    if not command.args:
        await message.answer("Использование: /remove_channel @channel_username")
        return

    username = _normalize(command.args.split()[0])
    if not re.fullmatch(r"@[a-z][a-z0-9_]{3,31}", username):
        await message.answer("Укажите username публичного канала, например @design_vacancy.")
        return
    async with session_scope() as session:
        removed = await Repository(session).delete_channel(username)

    runtime.channels = [
        c for c in runtime.channels if c.normalized_username != username
    ]
    save_channels(runtime.settings.channels_config_path, runtime.channels)
    runtime.reload_monitor_channels()
    await message.answer(
        f"{username} удалён." if removed else f"{username} не найден в базе."
    )


async def _toggle(message: Message, command: CommandObject, runtime: Runtime, enabled: bool) -> None:
    if not command.args:
        verb = "enable" if enabled else "disable"
        await message.answer(f"Использование: /{verb}_channel @channel_username")
        return
    username = _normalize(command.args.split()[0])
    if not re.fullmatch(r"@[a-z][a-z0-9_]{3,31}", username):
        await message.answer("Укажите username публичного канала, например @design_vacancy.")
        return
    async with session_scope() as session:
        ok = await Repository(session).set_channel_enabled(username, enabled)
    for channel in runtime.channels:
        if channel.normalized_username == username:
            channel.enabled = enabled
    save_channels(runtime.settings.channels_config_path, runtime.channels)
    runtime.reload_monitor_channels()
    state = "включён" if enabled else "выключен"
    await message.answer(f"{username} {state}." if ok else f"{username} не найден.")


@router.message(Command("enable_channel"))
async def cmd_enable_channel(
    message: Message, command: CommandObject, is_admin: bool, runtime: Runtime
) -> None:
    if not is_admin:
        await message.answer(DENIED)
        return
    await _toggle(message, command, runtime, enabled=True)


@router.message(Command("disable_channel"))
async def cmd_disable_channel(
    message: Message, command: CommandObject, is_admin: bool, runtime: Runtime
) -> None:
    if not is_admin:
        await message.answer(DENIED)
        return
    await _toggle(message, command, runtime, enabled=False)


@router.message(Command("set_score"))
async def cmd_set_score(
    message: Message, command: CommandObject, is_admin: bool, runtime: Runtime
) -> None:
    if not is_admin:
        await message.answer(DENIED)
        return
    if not command.args:
        await message.answer(
            "Текущие пороги:\n"
            f"forward = {runtime.forward_threshold}\n"
            f"review = {runtime.review_threshold}\n\n"
            "Изменить: /set_score forward=75 review=55"
        )
        return

    updates: dict[str, int] = {}
    for token in command.args.replace(",", " ").split():
        if "=" not in token:
            continue
        key, _, raw = token.partition("=")
        key = key.strip().lower()
        if key not in {"forward", "review"}:
            continue
        try:
            value = int(raw)
        except ValueError:
            await message.answer(f"Не число: {raw}")
            return
        if not 0 <= value <= 100:
            await message.answer("Порог должен быть в диапазоне 0-100.")
            return
        updates[key] = value

    if not updates:
        await message.answer("Нечего менять. Пример: /set_score forward=75 review=55")
        return

    forward = updates.get("forward", runtime.forward_threshold)
    review = updates.get("review", runtime.review_threshold)
    if review > forward:
        await message.answer("review не может быть выше forward.")
        return

    runtime.apply_thresholds(forward=forward, review=review)
    async with session_scope() as session:
        repo = Repository(session)
        await repo.set_filter("forward_threshold", str(forward))
        await repo.set_filter("review_threshold", str(review))
    await message.answer(f"Пороги обновлены: forward={forward}, review={review}.")


@router.message(Command("reclassify"))
async def cmd_reclassify(message: Message, is_admin: bool, runtime: Runtime) -> None:
    """Прогоняет последние сообщения через текущие правила. Ничего не пересылает."""
    if not is_admin:
        await message.answer(DENIED)
        return

    async with session_scope() as session:
        repo = Repository(session)
        messages = await repo.recent_messages(limit=50)
        changed = 0
        lines = []
        for item in messages:
            if not item.text:
                continue
            result = await runtime.classifier.classify(MessageContext(text=item.text))
            old = item.classification.decision if item.classification else "—"
            if result.decision.value != old:
                changed += 1
                lines.append(
                    f"• {old} → {result.decision.value} ({result.score}) "
                    f"{(item.text or '')[:60]}"
                )

    head = f"Переклассифицировано: {len(messages)}, изменилось решений: {changed}."
    body = "\n".join(lines[:15])
    await message.answer(f"{head}\n\n{body}" if body else head)
    await message.answer(
        "Пересылка по итогам /reclassify не выполняется — команда только "
        "показывает, как сработали бы текущие правила."
    )


@router.message(Command("logs"))
async def cmd_logs(message: Message, is_admin: bool) -> None:
    if not is_admin:
        await message.answer(DENIED)
        return
    async with session_scope() as session:
        rows = await Repository(session).recent_logs(limit=20)
    if not rows:
        await message.answer(
            "Технических событий нет. Полный лог: docker compose logs -f"
        )
        return
    lines = [
        f"{r.created_at:%m-%d %H:%M} {r.level} {r.event}: {(r.detail or '')[:90]}"
        for r in rows
    ]
    await message.answer("<pre>" + escape("\n".join(lines)) + "</pre>", parse_mode="HTML")


@router.message(Command("setup_topics"))
async def cmd_setup_topics(message: Message, is_admin: bool, runtime: Runtime) -> None:
    """Создаёт ветки рабочего чата, если это позволяют права бота."""
    if not is_admin:
        await message.answer(DENIED)
        return

    settings = runtime.settings
    chat_id = settings.target_chat_id
    report: list[str] = ["<b>Темы рабочего чата</b>", ""]

    try:
        chat = await runtime.bot.get_chat(chat_id)
    except Exception as exc:  # noqa: BLE001
        await message.answer(
            f"Не удалось получить рабочий чат {chat_id}: {exc}\n\n"
            "Проверьте TARGET_CHAT_ID и что бот добавлен в этот чат."
        )
        return

    if not getattr(chat, "is_forum", False):
        await message.answer(
            "Рабочий чат не является форумом.\n\n"
            "Включите в настройках группы «Темы» (Topics), затем выполните "
            "/setup_topics ещё раз. Ветки должны быть в одном чате — "
            "отдельные группы под категории создавать не нужно."
        )
        return

    wanted = [
        (Category.GRAPHIC_DESIGN, CATEGORY_LABELS[Category.GRAPHIC_DESIGN]),
        (Category.INFOGRAPHIC, CATEGORY_LABELS[Category.INFOGRAPHIC]),
        (Category.BRANDING, CATEGORY_LABELS[Category.BRANDING]),
        (Category.PRESENTATION, CATEGORY_LABELS[Category.PRESENTATION]),
        (Category.AI, CATEGORY_LABELS[Category.AI]),
    ]
    for category, title in wanted:
        existing = runtime.forwarder.topic_for(category)
        if existing:
            try:
                await runtime.bot.edit_forum_topic(
                    chat_id=chat_id, message_thread_id=existing,
                    name=title, icon_custom_emoji_id=TOPIC_ICON_IDS[category],
                )
            except TelegramBadRequest as exc:
                if "TOPIC_NOT_MODIFIED" not in str(exc).upper():
                    report.append(f"{title} — не удалось обновить: {escape(str(exc))}")
                    continue
            except Exception as exc:
                report.append(f"{title} — не удалось обновить: {escape(str(exc))}")
                continue
            report.append(f"{title} — настроена, id={existing}")
            continue
        try:
            topic = await runtime.bot.create_forum_topic(
                chat_id=chat_id, name=title, icon_custom_emoji_id=TOPIC_ICON_IDS[category],
            )
        except Exception as exc:  # noqa: BLE001
            report.append(f"{title} — не удалось создать: {escape(str(exc))}")
            continue
        async with session_scope() as session:
            await Repository(session).set_filter(
                f"topic:{chat_id}:{category.value}", str(topic.message_thread_id)
            )
        runtime.forwarder.set_topic(category, topic.message_thread_id)
        report.append(
            f"{title} — создана, id={topic.message_thread_id} "
            f"(сохранено в базе)"
        )

    report += [
        "",
        "Темы сохранены автоматически и переживут перезапуск.",
    ]
    await message.answer("\n".join(report), parse_mode="HTML")


@router.message(Command("access_help"))
async def cmd_access_help(message: Message, is_admin: bool) -> None:
    if not is_admin:
        await message.answer(DENIED)
        return
    await message.answer(ACCESS_HELP)
