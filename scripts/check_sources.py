"""Read-only Telegram access check. Does not join channels or send messages."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from telethon import errors, types, utils

from app.config.channels import load_channels
from app.config.settings import Settings
from app.telegram.account_reader import make_client


async def check(usernames):
    settings = Settings()
    client = make_client(settings)
    results = []
    try:
        await client.connect()
        if not await client.is_user_authorized():
            raise RuntimeError("Run setup.py to authorise your account first")
        for username in usernames:
            row = {"username": "@" + username.lstrip("@").lower()}
            try:
                entity = await client.get_entity(row["username"])
                if not isinstance(entity, types.Channel) or not entity.broadcast or not entity.username:
                    raise ValueError("Not a public broadcast channel")
                posts = await client.get_messages(entity, limit=5)
                row.update(
                    title=entity.title, telegram_chat_id=utils.get_peer_id(entity),
                    protected=bool(entity.noforwards), readable=True,
                    latest_post_utc=posts[0].date.isoformat() if posts else None,
                    checked_at_utc=datetime.now(timezone.utc).isoformat(),
                )
            except errors.FloodWaitError as exc:
                row.update(readable=False, error="FloodWait", retry_after=exc.seconds)
                results.append(row)
                print(json.dumps(row, ensure_ascii=True), flush=True)
                break
            except Exception as exc:
                row.update(readable=False, error=type(exc).__name__)
            results.append(row)
            print(json.dumps(row, ensure_ascii=True), flush=True)
            await asyncio.sleep(settings.source_request_interval)
    finally:
        await client.disconnect()
    output = ROOT / "data" / "verified_channels.json"
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return int(len(results) != len(usernames) or any(not row["readable"] or row.get("protected") for row in results))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("usernames", nargs="*")
    args = parser.parse_args()
    settings = Settings()
    usernames = args.usernames or [cfg.normalized_username for cfg in load_channels(settings.channels_config_path) if cfg.enabled]
    raise SystemExit(asyncio.run(check(usernames)))
