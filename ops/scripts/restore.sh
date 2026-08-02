#!/bin/sh
# Harvest Postgres restore. RESTORE INTO STAGING FIRST — never straight to production.
#   DATABASE_URL=postgres://user:pass@host:5432/target ./restore.sh /backups/harvest-<stamp>.dump
# Recreates the public schema and restores the archive, then prints row counts to verify.
set -eu

: "${DATABASE_URL:?DATABASE_URL is required}"
DUMP="${1:?usage: restore.sh <dump-file>}"
[ -f "$DUMP" ] || { echo "[restore] no such dump: $DUMP" >&2; exit 1; }

echo "[restore] verifying archive"
pg_restore --list "$DUMP" > /dev/null

if [ "${I_UNDERSTAND_THIS_DESTROYS_THE_TARGET:-}" != "yes" ]; then
  echo "[restore] refusing: set I_UNDERSTAND_THIS_DESTROYS_THE_TARGET=yes to proceed" >&2
  exit 1
fi

echo "[restore] resetting target schema"
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -c 'DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;'

echo "[restore] restoring $DUMP"
pg_restore --dbname="$DATABASE_URL" --no-owner --no-privileges --exit-on-error "$DUMP"

echo "[restore] verification row counts:"
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -c "
  SELECT 'organizations' t, count(*) FROM organizations_organization
  UNION ALL SELECT 'url_assets', count(*) FROM urls_urlasset
  UNION ALL SELECT 'monitors', count(*) FROM monitoring_healthmonitor
  UNION ALL SELECT 'short_links', count(*) FROM shortlinks_shortlink
  UNION ALL SELECT 'audit_events', count(*) FROM audit_auditevent;"
echo "[restore] done — now run: python manage.py check && verify tenant-scoped access"
