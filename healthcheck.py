#!/usr/bin/env python3
"""Docker healthcheck.

Проверяет, что основной цикл бота действительно работает: heartbeat-файл
обновлялся недавно И база отвечает на запрос. Живого процесса Python
недостаточно — залипший polling тоже даёт живой процесс.
"""

from __future__ import annotations

import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

HEALTH_FILE = Path(os.getenv("HEALTH_FILE", "./data/heartbeat"))
MAX_AGE = int(os.getenv("HEALTH_MAX_AGE_SECONDS", "180"))
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./data/leadjam.sqlite")


def fail(reason: str) -> None:
    print(f"unhealthy: {reason}", file=sys.stderr)
    sys.exit(1)


def main() -> None:
    if not HEALTH_FILE.exists():
        fail("heartbeat file is missing")

    try:
        stamp = datetime.fromisoformat(HEALTH_FILE.read_text(encoding="utf-8").strip())
    except ValueError:
        fail("heartbeat file is corrupted")
        return

    age = (datetime.now(tz=timezone.utc) - stamp).total_seconds()
    if age > MAX_AGE:
        fail(f"heartbeat is stale ({int(age)}s old)")

    if DATABASE_URL.startswith("sqlite"):
        db_path = DATABASE_URL.split("///", 1)[-1]
        if db_path and db_path != ":memory:":
            try:
                with sqlite3.connect(db_path, timeout=5) as conn:
                    conn.execute("SELECT 1 FROM channels LIMIT 1")
            except sqlite3.Error as exc:
                fail(f"database not reachable: {exc}")

    print("healthy")


if __name__ == "__main__":
    main()
