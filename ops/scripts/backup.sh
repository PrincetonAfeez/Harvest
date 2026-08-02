#!/bin/sh
# Harvest Postgres logical backup.
#   DATABASE_URL=postgres://user:pass@host:5432/db BACKUP_DIR=/backups ./backup.sh
# Writes a timestamped pg_dump custom-format archive and prunes beyond RETAIN_DAYS.
set -eu

: "${DATABASE_URL:?DATABASE_URL is required}"
BACKUP_DIR="${BACKUP_DIR:-/backups}"
RETAIN_DAYS="${RETAIN_DAYS:-14}"

mkdir -p "$BACKUP_DIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="$BACKUP_DIR/harvest-$STAMP.dump"

echo "[backup] dumping to $OUT"
pg_dump --dbname="$DATABASE_URL" --format=custom --no-owner --no-privileges --file="$OUT"

# Fail loudly if the dump is empty/unreadable — a silent bad backup is worse than none.
pg_restore --list "$OUT" > /dev/null
SIZE=$(wc -c < "$OUT")
if [ "$SIZE" -lt 1024 ]; then
  echo "[backup] FAILED: dump suspiciously small ($SIZE bytes)" >&2
  exit 1
fi

echo "[backup] ok: $OUT ($SIZE bytes)"
find "$BACKUP_DIR" -name 'harvest-*.dump' -type f -mtime +"$RETAIN_DAYS" -print -delete
echo "[backup] retention: kept last $RETAIN_DAYS days"
