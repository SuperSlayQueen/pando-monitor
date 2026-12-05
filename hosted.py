"""Entry point for hosting with a persistent /data disk. No interactive login."""
from __future__ import annotations

import base64
import gzip
import io
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

MAX_IMPORT_BYTES = 50 * 1024 * 1024
ROOT = Path(__file__).resolve().parent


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
    data_dir = Path(os.environ.get("PANDO_DATA_DIR", "/data/pando")).resolve()
    try:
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
