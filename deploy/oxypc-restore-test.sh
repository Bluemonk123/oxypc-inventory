#!/bin/bash
# Monthly restore check (Data Security Checklist E7, 2026-12-05).
# Restores the newest backup into a THROWAWAY database (oxypc_restore_test),
# counts a few key tables, then drops it. The live database is never touched.
#
#   sudo -u postgres bash deploy/oxypc-restore-test.sh [backup-file]
#   (OXYPC_BACKUP_KEY_FILE must be readable if backups are encrypted)
# Docker install (database in the oxypc-db container, no psql on the host):
#   sudo OXYPC_BACKUP_KEY_FILE=/etc/oxypc/backup.key bash deploy/oxypc-restore-test.sh
#   (OXYPC_DB_CONTAINER / OXYPC_DB_USER override oxypc-db / oxypc_user)
set -euo pipefail
DIR=${OXYPC_BACKUP_DIR:-/opt/oxypc/backups}
FILE=${1:-$(ls -t "$DIR"/oxypc_*.sql.gz* 2>/dev/null | head -1)}
[ -n "$FILE" ] && [ -f "$FILE" ] || { echo "No backup found in $DIR" >&2; exit 1; }
DB=oxypc_restore_test
C=${OXYPC_DB_CONTAINER:-oxypc-db}; U=${OXYPC_DB_USER:-oxypc_user}
# Database in a Docker container (DRServer2): the host may have the psql client
# tools but no server, so decide by whether the container is running.
if command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' 2>/dev/null | grep -qx "$C"; then
  psql()   { docker exec -i "$C" psql -U "$U" "$@"; }
  dropdb() { docker exec "$C" dropdb -U "$U" "$@"; }
  createdb() { docker exec "$C" createdb -U "$U" "$@"; }
fi
echo "Restoring $FILE into $DB ..."
dropdb --if-exists "$DB"
createdb "$DB"
if [[ "$FILE" == *.enc ]]; then
  openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass "file:${OXYPC_BACKUP_KEY_FILE:?set OXYPC_BACKUP_KEY_FILE}" -in "$FILE" | gunzip | psql -q -v ON_ERROR_STOP=1 "$DB" >/dev/null
else
  gunzip -c "$FILE" | psql -q -v ON_ERROR_STOP=1 "$DB" >/dev/null
fi
for t in users devices lots work_orders sales audit_logs; do
  printf '%-12s %s rows\n' "$t" "$(psql -tA "$DB" -c "select count(*) from $t" 2>/dev/null || echo '?')"
done
dropdb "$DB"
echo "Restore test OK — $(date '+%d-%m-%Y %H:%M') — record this date in the backup log."
