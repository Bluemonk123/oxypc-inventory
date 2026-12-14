#!/bin/bash
# Runs ON the server being overwritten (Production = DRServer2, or Staging = 10.199).
#   bash oxypc_server_restore.sh <bundle.tgz> <production|staging>
# Replaces that server's data AND attachments with the bundle made by SYNC_DATABASES.bat.
#   1. backs up the server's current data + attachments to ~/oxypc_<role>_before_<time>.*
#   2. stops the app, recreates an empty database, loads the copy
#   3. starts the app and replaces attachments (uploads, stress reports, payment proofs)
#   4. Staging only: switches webhooks off (Staging must never send to real systems)
#   5. checks the app is healthy and prints record counts
# Works whether the database runs in the oxypc-db container or as the server's own PostgreSQL.
set -e
BUNDLE="$1"
ROLE="$2"
STAMP="$(date +%Y%m%d_%H%M)"
WORK="$HOME/oxypc_sync_work"
[ -f "$BUNDLE" ] || { echo "STOPPED: $BUNDLE not found."; exit 1; }
[ "$ROLE" = "production" ] || [ "$ROLE" = "staging" ] || { echo "STOPPED: say production or staging."; exit 1; }

sudo rm -rf "$WORK"; mkdir -p "$WORK"
tar xzf "$BUNDLE" -C "$WORK"
[ "$(head -c 5 "$WORK/db.dump")" = "PGDMP" ] || { echo "STOPPED: no database copy inside $BUNDLE."; exit 1; }

if sudo docker ps -a --format '{{.Names}}' | grep -qx oxypc-db; then
  IN_DOCKER=1
  q()       { sudo docker exec oxypc-db psql -U oxypc_user -d "$1" -q -tA -c "$2"; }
  dump()    { sudo docker exec oxypc-db pg_dump -U oxypc_user -d oxypc_db -Fc; }
  restore() { sudo docker exec -i oxypc-db pg_restore -U oxypc_user -d oxypc_db --no-owner --no-acl --role=oxypc_user; }
  OWNER=oxypc_user
else
  IN_DOCKER=""
  q()       { sudo -u postgres psql -d "$1" -q -tA -c "$2"; }
  dump()    { sudo -u postgres pg_dump -d oxypc_db -Fc; }
  OWNER="$(q postgres "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname='oxypc_db'")"
  [ -n "$OWNER" ] || OWNER=postgres
  restore() { sudo -u postgres pg_restore -d oxypc_db --no-owner --no-acl --role="$OWNER"; }
fi

echo "==> 1/5  Backing up this server's current data and attachments"
dump > ~/oxypc_${ROLE}_before_$STAMP.dump
mkdir -p "$WORK/old/static"
for p in uploads static/stress_reports private_uploads; do
  sudo docker cp oxypc-app:/app/$p "$WORK/old/$p" 2>/dev/null || true
done
sudo tar czf ~/oxypc_${ROLE}_before_$STAMP.files.tgz -C "$WORK/old" . 2>/dev/null || true
echo "    saved ~/oxypc_${ROLE}_before_$STAMP.dump and .files.tgz"

echo "==> 2/5  Loading the database copy (a minute or two - the app is offline meanwhile)"
sudo docker stop oxypc-app >/dev/null
q postgres "DROP DATABASE IF EXISTS oxypc_db WITH (FORCE);"
q postgres "CREATE DATABASE oxypc_db OWNER \"$OWNER\";"
restore < "$WORK/db.dump" 2>&1 | grep -i "error" | head -15 || true

echo "==> 3/5  Starting the app and replacing attachments"
sudo docker start oxypc-app >/dev/null
for p in uploads static/stress_reports private_uploads; do
  sudo docker exec -u 0 oxypc-app sh -c "mkdir -p /app/$p && find /app/$p -mindepth 1 -not -name .gitkeep -delete"
  if [ -d "$WORK/files/$p" ]; then
    sudo docker cp "$WORK/files/$p/." oxypc-app:/app/$p/
  fi
  sudo docker exec -u 0 oxypc-app chown -R 1000:1000 /app/$p
  n=$(sudo docker exec oxypc-app sh -c "find /app/$p -type f | wc -l")
  printf "    %-22s %s files\n" "$p" "$n"
done

if [ "$ROLE" = "staging" ]; then
  echo "==> 4/5  Switching webhooks off in Staging"
  q oxypc_db "DO \$\$ BEGIN IF to_regclass('public.webhooks') IS NOT NULL THEN UPDATE webhooks SET is_active = false; END IF; END \$\$;"
else
  echo "==> 4/5  Production: webhooks left as they are in the copy (check Settings > Webhooks)"
fi

echo "==> 5/5  Checking"
sudo docker restart oxypc-app >/dev/null
OK=""
for i in $(seq 1 40); do
  for port in 8003 8000 8001 80; do
    if curl -sf "http://localhost:$port/health" >/dev/null; then OK=1; break 2; fi
  done
  sleep 3
done
for t in users lots devices sales; do
  n=$(q oxypc_db "SELECT count(*) FROM $t" 2>/dev/null || echo n/a)
  printf "    %-8s %s\n" "$t" "$n"
done
sudo rm -rf "$WORK" "$BUNDLE"
if [ -n "$OK" ]; then
  echo "DONE. ${ROLE^} has the copied data and attachments."
else
  echo "WARNING: the app did not answer in 2 minutes. Check: sudo docker logs --tail 50 oxypc-app"
  exit 1
fi
