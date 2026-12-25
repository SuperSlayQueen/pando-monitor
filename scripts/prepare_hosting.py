"""Prepare private Botdepo configuration locally. Never prints secrets."""
from __future__ import annotations

import base64
import gzip
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import set_key
from sqlalchemy.engine import make_url
from telethon.crypto import AuthKey
from telethon.sessions import StringSession

from app.config.settings import Settings


def prepare() -> Path:
    settings = Settings()
    destination = ROOT / "deployment"
    destination.mkdir(exist_ok=True)
    snapshot = destination / "hosting-state.sqlite"
    database = Path(make_url(settings.database_url).database)
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as source, closing(sqlite3.connect(snapshot)) as copy:
        source.backup(copy)
    with closing(sqlite3.connect(snapshot)) as db:
        overrides = dict(db.execute("SELECT key,value FROM filters"))
    session_string = settings.telegram_session_string
    if not session_string:
        session_file = str(settings.telegram_session)
        if not session_file.endswith(".session"):
            session_file += ".session"
        with closing(sqlite3.connect(Path(session_file).resolve().as_uri() + "?mode=ro", uri=True)) as db:
            dc, address, port, key = db.execute("SELECT dc_id,server_address,port,auth_key FROM sessions").fetchone()
        session = StringSession()
        session.set_dc(dc, address, port)
        session.auth_key = AuthKey(key)
        session_string = session.save()
    payload = base64.b64encode(gzip.compress(snapshot.read_bytes())).decode("ascii")
    if len(payload) > 100_000:
        raise ValueError("Import exceeds the safe environment-variable budget")
    values = {
        "BOT_TOKEN": settings.bot_token,
        "TARGET_CHAT_ID": str(settings.target_chat_id),
        "ADMIN_CHAT_ID": str(settings.admin_chat_id or ""),
        "ADMIN_IDS": json.dumps(settings.admin_ids),
        "TELEGRAM_API_ID": str(settings.telegram_api_id),
        "TELEGRAM_API_HASH": settings.telegram_api_hash,
        "TELEGRAM_SESSION_STRING": session_string,
        "SOURCE_MODE": "account",
        "SOURCE_LOOKBACK_HOURS": "24",
        "SOURCE_POLL_INTERVAL": str(settings.source_poll_interval),
        "SOURCE_REQUEST_INTERVAL": str(settings.source_request_interval),
        "AI_CLASSIFICATION_ENABLED": "false",
        "TIMEZONE": settings.timezone,
        "PANDO_DATA_DIR": "/data/pando",
        "PANDO_DATABASE_IMPORT": payload,
    }
    for category, explicit_id in settings.topic_map.items():
        topic_id = explicit_id or overrides.get(f"topic:{settings.target_chat_id}:{category.value}")
        if topic_id:
            values[f"{category.value.upper()}_TOPIC_ID"] = str(topic_id)
    result = destination / "botdepo-private.env"
    result.write_text("# Private hosting configuration. Never commit or share publicly.\n", encoding="utf-8")
    result.chmod(0o600)
    for name, value in values.items():
        set_key(str(result), name, value)
    combined = destination / "botdepo-config.txt"
    combined.write_text(base64.b64encode(gzip.compress(json.dumps(values).encode("utf-8"))).decode("ascii"), encoding="ascii")
    combined.chmod(0o600)
    print("Prepared private configuration: " + str(result))
    print("Single protected variable PANDO_CONFIG_IMPORT: " + str(combined))
    print("Variable names: " + ", ".join(values))
    print("Compressed database import bytes: " + str(len(payload)))
    return result


if __name__ == "__main__":
    import os
    os.chdir(ROOT)
    try:
        prepare()
    except Exception as exc:
        print("Hosting configuration preparation failed: " + type(exc).__name__)
        raise SystemExit(1)
