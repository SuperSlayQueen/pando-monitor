#!/usr/bin/env bash
# Резервная копия базы LeadJam.
# Использование:  ./scripts/backup.sh [каталог]
# В cron:         0 4 * * * /opt/leadjam/scripts/backup.sh /opt/leadjam/backups
set -euo pipefail

DEST="${1:-./backups}"
STAMP="$(date +%Y%m%d-%H%M%S)"
mkdir -p "$DEST"

# .backup — безопасный способ копировать SQLite на живой базе:
# обычный cp может поймать несогласованное состояние при включённом WAL.
docker compose exec -T bot \
  python -c "import sqlite3,sys; src=sqlite3.connect('/app/data/leadjam.sqlite'); dst=sqlite3.connect('/tmp/backup.sqlite'); src.backup(dst); dst.close(); src.close()"

docker compose cp bot:/tmp/backup.sqlite "$DEST/leadjam-$STAMP.sqlite"
docker compose exec -T bot rm -f /tmp/backup.sqlite

# Храним последние 14 копий.
ls -1t "$DEST"/leadjam-*.sqlite 2>/dev/null | tail -n +15 | xargs -r rm --

echo "Backup saved: $DEST/leadjam-$STAMP.sqlite"
