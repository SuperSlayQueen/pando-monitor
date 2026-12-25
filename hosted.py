"""Entry point for hosting with a persistent /data disk. No interactive login."""
from __future__ import annotations

import base64
import gzip
import io
import json
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

MAX_IMPORT_BYTES = 50 * 1024 * 1024
ROOT = Path(__file__).resolve().parent
IMPORT_KEYS = {
    "BOT_TOKEN", "TARGET_CHAT_ID", "ADMIN_CHAT_ID", "ADMIN_IDS",
    "TELEGRAM_API_ID", "TELEGRAM_API_HASH", "TELEGRAM_SESSION_STRING",
    "SOURCE_MODE", "SOURCE_LOOKBACK_HOURS", "SOURCE_POLL_INTERVAL",
    "SOURCE_REQUEST_INTERVAL", "AI_CLASSIFICATION_ENABLED", "TIMEZONE",
    "PANDO_DATA_DIR", "PANDO_DATABASE_IMPORT", "GRAPHIC_DESIGN_TOPIC_ID",
    "INFOGRAPHIC_TOPIC_ID", "BRANDING_TOPIC_ID", "PRESENTATION_TOPIC_ID", "AI_TOPIC_ID",
}


def consume_configuration(environ=None) -> None:
    environ = os.environ if environ is None else environ
    encoded = environ.get("PANDO_CONFIG_IMPORT")
    parts = {key for key in environ if key.startswith("PANDO_CONFIG_IMPORT_")}
    if parts:
        count = int(environ.get("PANDO_CONFIG_IMPORT_PARTS", "0"))
        if not 1 <= count <= 100:
            raise ValueError("Configuration parts are incomplete")
        expected = {f"PANDO_CONFIG_IMPORT_{i:03d}" for i in range(1, count + 1)}
        if parts != expected | {"PANDO_CONFIG_IMPORT_PARTS"}:
            raise ValueError("Configuration parts are incomplete")
        encoded = "".join(environ[key] for key in sorted(expected))
    if encoded:
        import_configuration(encoded, environ)
    for key in parts | {"PANDO_CONFIG_IMPORT"}:
        environ.pop(key, None)


def import_configuration(encoded: str, environ=None) -> None:
    environ = os.environ if environ is None else environ
    with gzip.GzipFile(fileobj=io.BytesIO(base64.b64decode(encoded, validate=True))) as source:
        payload = source.read(1024 * 1024 + 1)
    if len(payload) > 1024 * 1024:
        raise ValueError("Configuration import is too large")
    values = json.loads(payload)
    if not isinstance(values, dict) or set(values) - IMPORT_KEYS:
        raise ValueError("Unknown configuration keys")
    if any(not isinstance(value, str) for value in values.values()):
        raise ValueError("Configuration values must be strings")
    for key, value in values.items():
        # Explicit settings in the hosting dashboard override imported settings.
        environ.setdefault(key, value)


def prepare_state(data_dir: Path, seed_config: Path, encoded_database: str | None) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    database = data_dir / "leadjam.sqlite"
    # A deployment may retain the import secret. Never overwrite live state.
    if encoded_database and not database.exists():
        compressed = base64.b64decode(encoded_database, validate=True)
        with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as source:
            contents = source.read(MAX_IMPORT_BYTES + 1)
        if len(contents) > MAX_IMPORT_BYTES or not contents.startswith(b"SQLite format 3\x00"):
            raise ValueError("Invalid database import")
        temporary = data_dir / "database-import.tmp"
        try:
            temporary.write_bytes(contents)
            temporary.chmod(0o600)
            with closing(sqlite3.connect(temporary.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("Database import integrity check failed")
                if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='filters'").fetchone():
                    raise ValueError("Pando database schema is missing")
            temporary.replace(database)
        finally:
            temporary.unlink(missing_ok=True)
    channels = data_dir / "channels.yaml"
    if not channels.exists():
        shutil.copyfile(seed_config, channels)


def main() -> int:
    try:
        consume_configuration()
        data_dir = Path(os.environ.get("PANDO_DATA_DIR", "/data/pando")).resolve()
        prepare_state(data_dir, ROOT / "app/config/channels.yaml", os.environ.get("PANDO_DATABASE_IMPORT"))
    except Exception as exc:
        # Do not log encoded data or exceptions containing credential values.
        print("Pando storage preparation failed: " + type(exc).__name__, flush=True)
        return 2
    os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///" + (data_dir / "leadjam.sqlite").as_posix())
    os.environ.setdefault("CHANNELS_CONFIG_PATH", str(data_dir / "channels.yaml"))
    os.environ.setdefault("HEALTH_FILE", str(data_dir / "heartbeat"))
    os.environ.setdefault("TELEGRAM_SESSION", str(data_dir / "reader"))
    # The import has already been applied; the app never needs it.
    os.environ.pop("PANDO_DATABASE_IMPORT", None)
    from main import main as run_bot
    return run_bot()


if __name__ == "__main__":
    raise SystemExit(main())
