#!/bin/bash
# Runs ON the server being copied FROM (Production = DRServer2, or Staging = 10.199).
#   bash oxypc_server_export.sh <stamp>
# Read only: makes /tmp/oxypc_sync_<stamp>.tgz = database copy + attachments
# (uploads, stress reports, partner payment proofs). Nothing on the server changes.
set -e
STAMP="$1"
D="/tmp/oxypc_sync_$STAMP"
OUT="/tmp/oxypc_sync_$STAMP.tgz"
sudo rm -rf "$D"; mkdir -p "$D/files/static"
if sudo docker ps -a --format '{{.Names}}' | grep -qx oxypc-db; then
  sudo docker exec oxypc-db pg_dump -U oxypc_user -d oxypc_db -Fc > "$D/db.dump"
else
  sudo -u postgres pg_dump -d oxypc_db -Fc > "$D/db.dump"
fi
[ "$(head -c 5 "$D/db.dump")" = "PGDMP" ] || { echo "STOPPED: database copy failed."; exit 1; }
for p in uploads static/stress_reports private_uploads; do
  sudo docker cp "oxypc-app:/app/$p" "$D/files/$p" 2>/dev/null || true
done
sudo tar czf "$OUT" -C "$D" .
sudo rm -rf "$D"
sudo chmod 644 "$OUT"
ls -lh "$OUT"
