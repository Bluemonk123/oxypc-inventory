#!/bin/bash
# OxyPC nightly backup wrapper — install to /usr/local/bin/oxypc-backup
#
#   sudo cp deploy/oxypc-backup.sh /usr/local/bin/oxypc-backup
#   sudo chmod 755 /usr/local/bin/oxypc-backup
#
# Why this exists instead of calling `python scripts/backup_db.py` directly:
# that script's main() ALWAYS prunes backups older than RETENTION_DAYS (30).
# Deleting backups on a schedule is a decision the operator should make
# explicitly, not something a cron job does silently. This wrapper calls
# run_backup() only, and prunes solely when OXYPC_BACKUP_PRUNE=1 is set.
#
# Keeping everything costs almost nothing here: a gzipped dump of this
# database is ~2MB, so a decade of nightly backups is under 8GB. The far more
# expensive mistake is discovering that the backup you needed was pruned.
#
# Encryption + off-site copy (Data Security Checklist E7, 2026-12-05), both optional:
#   OXYPC_BACKUP_KEY_FILE=/etc/oxypc/backup.key     -> each dump is also written as
#       <file>.enc (AES-256, openssl) and the plain .sql.gz is removed. The service
#       runs as www-data, so the key must be owner root, group www-data, mode 640
#       (see docs/security-server-steps.md step 5). KEEP A COPY OF THE KEY OFF THE
#       SERVER — without it no restore.
#   OXYPC_BACKUP_REMOTE="gdrive:oxypc-backups"      -> rclone copies the file there, or
#   OXYPC_BACKUP_REMOTE="user@host:/backups/oxypc"  -> scp copies it there (SSH key login).
# Put them in /etc/default/oxypc-backup (EnvironmentFile of oxypc-backup.service).
# Restore check: deploy/oxypc-restore-test.sh restores the newest backup into a
# throwaway database and counts rows — run it monthly.
set -euo pipefail
cd /opt/oxypc
if [ ! -x /opt/oxypc/venv/bin/python ] && command -v docker >/dev/null 2>&1; then
  # Docker install (2026-12-05): no venv on the host — run the same backup script
  # inside the app container; its /app/backups is the host's /opt/oxypc/backups.
  # Needs the service to run as root (docker access) — see
  # docs/security-server-steps.md step 5.
  OUT=$(docker exec "${OXYPC_APP_CONTAINER:-oxypc-app}" python /app/scripts/backup_db.py --no-prune)
  echo "$OUT"
  NAME=$(printf '%s\n' "$OUT" | sed -n 's/^Backup saved: \([^ ]*\).*/\1/p' | tail -1)
  OUT="BACKUP_FILE=/opt/oxypc/backups/$NAME"
else
OUT=$(/opt/oxypc/venv/bin/python - <<'PY'
import sys, importlib.util
sys.path.insert(0, "/opt/oxypc")

# Load backup_db.py as a module rather than running it. Because __name__ is
# "bk" and not "__main__", its main() (which would prune) never fires.
spec = importlib.util.spec_from_file_location("bk", "/opt/oxypc/scripts/backup_db.py")
bk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bk)

path = bk.run_backup()
print(f"BACKUP_FILE={path}")

import os
if os.environ.get("OXYPC_BACKUP_PRUNE") == "1":
    bk.prune_old_backups()
else:
    files = sorted(bk.BACKUP_DIR.glob("oxypc_*.sql.gz"))
    total = sum(f.stat().st_size for f in files) / (1024 * 1024)
    print(f"Retained {len(files)} backup(s), {total:.1f} MB total (pruning disabled)")
PY
)
fi
echo "$OUT"
FILE=$(printf '%s\n' "$OUT" | sed -n 's/^BACKUP_FILE=//p' | tail -1)
[ -n "$FILE" ] && [ -f "$FILE" ] || { echo "Backup file not found" >&2; exit 1; }

if [ -n "${OXYPC_BACKUP_KEY_FILE:-}" ]; then
  openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass "file:$OXYPC_BACKUP_KEY_FILE" \
    -in "$FILE" -out "$FILE.enc"
  rm -f "$FILE"
  FILE="$FILE.enc"
  # Same owner as the backups folder, so the app (Docker: uid 1000) can list and
  # serve it on the admin Database Backup page.
  [ "$(id -u)" = 0 ] && chown --reference="$(dirname "$FILE")" "$FILE" 2>/dev/null || true
  echo "Encrypted: $FILE"
fi

if [ -n "${OXYPC_BACKUP_REMOTE:-}" ]; then
  case "$OXYPC_BACKUP_REMOTE" in
    *@*:*) scp -q -o BatchMode=yes "$FILE" "$OXYPC_BACKUP_REMOTE/" ;;
    *)     rclone copy "$FILE" "$OXYPC_BACKUP_REMOTE" ;;
  esac
  echo "Copied off-site: $OXYPC_BACKUP_REMOTE"
fi
