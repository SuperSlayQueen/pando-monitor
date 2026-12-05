"""Interactive local configuration. Never paste login codes into a chat."""
from __future__ import annotations

import asyncio
import getpass
import os
from pathlib import Path

from aiogram import Bot
from dotenv import dotenv_values, set_key
from telethon import TelegramClient
from telethon import utils

ROOT = Path(__file__).resolve().parent


class SetupError(ValueError):
    pass


async def configure():
    os.chdir(ROOT)
    path = ROOT / ".env"
    values = dict(dotenv_values(path)) if path.exists() else {}
    print("LeadJam: бесплатное чтение публичных каналов через ваш аккаунт.")
    print("Создайте бота в @BotFather. API ID и API hash: https://my.telegram.org → API development tools.")
    print("Вход и пароль вводятся только здесь. Скрипт не отправляет сообщения и не подписывается на каналы.")
    token = getpass.getpass("BOT_TOKEN (Enter — оставить прежний): ").strip() or values.get("BOT_TOKEN")
    if not token:
        raise SetupError("Нужен токен бота от @BotFather")
    bot = Bot(token)
    client = None
    try:
        me = await bot.get_me()
        print(f"Бот: @{me.username}. Добавьте его администратором только в рабочую группу.")
        raw_id = input("TELEGRAM_API_ID (Enter — прежний): ").strip() or values.get("TELEGRAM_API_ID")
        api_id = int(raw_id or "0")
        api_hash = getpass.getpass("TELEGRAM_API_HASH (Enter — прежний): ").strip() or values.get("TELEGRAM_API_HASH")
        if api_id <= 0 or not api_hash:
            raise SetupError("Заполните API ID и API hash своего приложения Telegram")
        session = Path(values.get("TELEGRAM_SESSION") or ROOT / "data" / "reader")
        session.parent.mkdir(parents=True, exist_ok=True)
        client = TelegramClient(str(session), api_id, api_hash, receive_updates=False)
        await client.start(
            phone=lambda: input("Номер Telegram с кодом страны (например +7…): ").strip(),
            code_callback=lambda: getpass.getpass("Код входа из Telegram: ").strip(),
            password=lambda: getpass.getpass("Пароль двухэтапной аутентификации: "),
        )
        account = await client.get_me()
        if account.bot:
            raise SetupError("Для чтения нужен пользовательский Telegram-аккаунт")
        print(f"Аккаунт подключён. Ваш ID: {account.id}")
        print("Введите ID рабочей группы (-100…) или её @username.")
        target = input(f"TARGET_CHAT_ID [{values.get('TARGET_CHAT_ID') or ''}]: ").strip() or values.get("TARGET_CHAT_ID")
        if not target:
            print("Выберите рабочую группу из ваших недавних чатов:")
            groups = []
            async for dialog in client.iter_dialogs(limit=100):
                if dialog.is_group:
                    groups.append(dialog)
                    print(f"  {len(groups)}. {dialog.name} ({utils.get_peer_id(dialog.entity)})")
            if not groups:
                raise SetupError("Создайте рабочую группу в Telegram, добавьте бота администратором и повторите настройку.")
            selection = int(input("Номер группы из списка: "))
            if not 1 <= selection <= len(groups):
                raise SetupError("Неверный номер группы")
            target = str(utils.get_peer_id(groups[selection - 1].entity))
        chat = await bot.get_chat(int(target) if target.lstrip("-").isdigit() else target)
        if chat.type not in {"group", "supergroup"}:
            raise SetupError("Рабочий чат должен быть группой")
        member = await bot.get_chat_member(chat.id, me.id)
        if member.status != "administrator":
            raise SetupError("Добавьте бота администратором в рабочую группу и повторите настройку")
        print(f"Рабочая группа: {chat.title}, ID {chat.id}")
        if not chat.is_forum:
            print("Темы пока выключены. Включите их для разделения заказов по категориям.")
        elif not member.can_manage_topics:
            print("Для /setup_topics включите боту право «Управление темами».")
        if not path.exists():
            path.write_text((ROOT / ".env.example").read_text(encoding="utf-8"), encoding="utf-8")
        updates = {
            "BOT_TOKEN": token, "TARGET_CHAT_ID": str(chat.id),
            "ADMIN_IDS": values.get("ADMIN_IDS") or str(account.id),
            "ADMIN_CHAT_ID": values.get("ADMIN_CHAT_ID") or str(account.id),
            "SOURCE_MODE": "account", "TELEGRAM_API_ID": str(api_id),
            "TELEGRAM_API_HASH": api_hash, "TELEGRAM_SESSION": str(session),
            "AI_CLASSIFICATION_ENABLED": "false",
        }
        for key, value in updates.items():
            set_key(str(path), key, value)
        print("Настройки сохранены в .env. Сессия аккаунта хранится в data; никому её не передавайте.")
        print("Запуск: python main.py. Затем напишите боту /start и /setup_topics.")
    finally:
        if client:
            await client.disconnect()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(configure())
    except KeyboardInterrupt:
        print("Настройка прервана.")
        raise SystemExit(1)
    except SetupError as exc:
        print(str(exc))
        raise SystemExit(1)
    except Exception as exc:
        # Avoid printing exceptions containing tokens, phone numbers or passwords.
        print(f"Настройка не завершена ({type(exc).__name__}). Проверьте данные, сеть и права бота; повторите запуск.")
        raise SystemExit(1)
