"""Configuration and connectivity checks without sending messages."""
from __future__ import annotations

import argparse
import asyncio
import sys

from pydantic import ValidationError

from app.config.channels import load_channels
from app.config.settings import Settings


async def check(online=False):
    try:
        settings = Settings()
    except ValidationError as exc:
        print("Конфигурация не готова. Запустите python setup.py. Ошибки полей:")
        for error in exc.errors(include_input=False, include_context=False):
            print("  " + ".".join(map(str, error["loc"])) + ": " + error["type"])
        return 1
    channels = [c for c in load_channels(settings.channels_config_path) if c.enabled]
    print(f"Режим: {settings.source_mode}; активных источников: {len(channels)}; AI: {settings.ai_classification_enabled}")
    problems = []
    if not settings.admin_ids:
        problems.append("ADMIN_IDS пуст: некому управлять ботом")
    if not channels:
        problems.append("Нет включённых источников")
    if settings.source_mode == "account":
        if not settings.telegram_api_id or not settings.telegram_api_hash:
            problems.append("Нужны TELEGRAM_API_ID и TELEGRAM_API_HASH")
        session_file = str(settings.telegram_session)
        if not session_file.endswith(".session"):
            session_file += ".session"
        from pathlib import Path
        if not settings.telegram_session_string and not Path(session_file).exists():
            problems.append("Нет сессии аккаунта: выполните python setup.py")
    for problem in problems:
        print("ОШИБКА: " + problem)
    if problems:
        return 1
    if online:
        from aiogram import Bot
        bot = Bot(settings.bot_token)
        client = None
        failures = 0
        try:
            me = await bot.get_me()
            chat = await bot.get_chat(settings.target_chat_id)
            print(f"Бот @{me.username}; рабочий чат {chat.id}: доступен")
            if settings.source_mode == "account":
                from app.telegram.account_reader import make_client
                client = make_client(settings)
                await client.connect()
                if not await client.is_user_authorized():
                    print("ОШИБКА: сессия отозвана. Повторите python setup.py")
                    return 1
                from telethon import types, errors
                for cfg in channels:
                    try:
                        entity = await client.get_entity(cfg.normalized_username)
                        if not isinstance(entity, types.Channel) or not entity.broadcast or not entity.username:
                            raise ValueError("Not a public broadcast channel")
                        await client.get_messages(entity, limit=1)
                        print(f"OK {cfg.normalized_username}")
                    except errors.FloodWaitError as exc:
                        print(f"Telegram просит паузу {exc.seconds} с. Проверка остановлена.")
                        return 1
                    except Exception as exc:
                        print(f"НЕДОСТУПЕН {cfg.normalized_username}: {type(exc).__name__}")
                        failures += 1
                    await asyncio.sleep(settings.source_request_interval)
            return int(failures > 0)
        finally:
            if client:
                await client.disconnect()
            await bot.session.close()
    print("Локальная конфигурация готова. Проверка Telegram: python doctor.py --online")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--online", action="store_true")
    args = parser.parse_args()
    try:
        sys.exit(asyncio.run(check(args.online)))
    except Exception as exc:
        print(f"Проверка не завершена: {type(exc).__name__}")
        sys.exit(1)
