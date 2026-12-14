#!/bin/bash
# ===========================================================================
#  OxyPC STAGING - ONE launcher for everything on this Mac.
#  Double-click it and pick a number. (If macOS says it can't be opened:
#  right-click > Open > Open once. Or in Terminal type  bash  and a space,
#  drag this file in, press Enter.)
#  Staging lives in ~/Documents/OxyPC-Staging (app/, pgdata/, backups).
#  The server scripts it needs are inside this file.
#  Built from local_setup/mac/src/launcher.sh by local_setup/build_launchers.py
# ===========================================================================
ROOT="$HOME/Documents/OxyPC-Staging"
APP="$ROOT/app"
PGDATA="$ROOT/pgdata"
PORT=5433
SUPERFILE="$ROOT/staging_db_superuser_password.txt"
BACKUPS="$ROOT/OxyPC-Staging-Backups"
DLDIR="$BACKUPS/from-servers"
REPO="https://github.com/Bluemonk123/oxypc-inventory.git"
SELF="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
TMPD="${TMPDIR:-/tmp}/oxypc_launcher"
AUTOSTART_FILE="$ROOT/.oxypc_autostart.command"
PROD_LOGIN="ciuser@172.16.20.28"     # PRODUCTION  = DRServer2, app.oxypc.com
STAG_LOGIN="root@10.199.206.109"     # STAGING server = app.oxypc.org

step() { echo; echo "==> $1"; }
ok()   { echo "    OK  $1"; }
warn() { echo "    $1"; }
fail() { echo; echo "STOPPED: $1"; return 1; }
pause() { echo; read -r -p "Press Enter to go back to the menu " _; }

# ---------------------------------------------------------------------------
write_helpers() {
  mkdir -p "$TMPD"
  cat > "$TMPD/oxypc_server_export.sh" <<'OXY_EMBED_END_1'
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
OXY_EMBED_END_1
  cat > "$TMPD/oxypc_server_restore.sh" <<'OXY_EMBED_END_2'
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
OXY_EMBED_END_2
  cat > "$TMPD/oxypc-docker-install.sh" <<'OXY_EMBED_END_3'
#!/bin/bash
# =============================================================================
#  OxyPC Inventory - Docker install / reinstall script (Ubuntu 22.04 / 24.04)
#  Made 2026-11-25 from the DRServer2 Staging setup (http://172.16.20.28:8002).
#
#  WHAT IT DOES
#    1. Installs Docker if it is missing (skips if already installed)
#    2. Downloads the app code from GitHub into /opt/oxypc (asks for your
#       GitHub username + token the first time)
#    3. Starts a private PostgreSQL 17 database container (oxypc-db)
#    4. Writes /opt/oxypc/.env with a random database password + secret keys
#    5. Optionally loads data from a backup file (pg_dump -Fc) and switches
#       webhooks off, so a copy never sends messages to real systems
#    6. Builds and starts the app container (oxypc-app) on the chosen port
#    7. Optionally sets up auto-update: every 2 minutes it checks GitHub and
#       rebuilds when the branch has new code (rolls back if it fails)
#
#  It only creates/changes things named oxypc-*. Other containers on the
#  server are never touched.
#
#  HOW TO USE (on the server, as a user with sudo):
#    1. Copy this file to the server, e.g. from your PC:
#         scp oxypc-docker-install.sh ciuser@<server-ip>:~/
#    2. On the server:
#         chmod +x ~/oxypc-docker-install.sh
#         ~/oxypc-docker-install.sh
#    Optional settings (put in front of the command):
#         PORT=8002            port people open in the browser (default 8002)
#         BRANCH=staging       GitHub branch: staging or main (default staging)
#         DUMP=~/backup.dump   load this backup instead of starting empty
#         AUTODEPLOY=yes       set up the 2-minute auto-update (default yes)
#    Example - fresh copy of production data on port 8002:
#         DUMP=~/oxypc_prod_2026-11-25.dump ~/oxypc-docker-install.sh
#
#  AFTER INSTALL
#    Open:        http://<server-ip>:<PORT>
#    Logs:        sudo docker logs -f oxypc-app
#    Update now:  sudo systemctl start oxypc-testing-deploy.service
#    Auto-update log: sudo journalctl -u oxypc-testing-deploy --no-pager | tail
# =============================================================================
set -e

PORT="${PORT:-8002}"
BRANCH="${BRANCH:-staging}"
DUMP="${DUMP:-}"
AUTODEPLOY="${AUTODEPLOY:-yes}"
REPO="https://github.com/Bluemonk123/oxypc-inventory.git"
APP_DIR="/opt/oxypc"
NET="oxypc-net"
DB_VOLUME="oxypc_pgdata"

say() { echo; echo "==> $*"; }

# --- 1. Docker --------------------------------------------------------------
if ! command -v docker >/dev/null 2>&1; then
  say "Installing Docker"
  sudo apt-get update
  sudo apt-get install -y ca-certificates curl git
  sudo install -m 0755 -d /etc/apt/keyrings
  sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  sudo chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
    | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
  sudo apt-get update
  sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
else
  say "Docker already installed: $(docker --version)"
fi
command -v git >/dev/null 2>&1 || sudo apt-get install -y git

# Stop if an OxyPC install already exists (never overwrite by accident)
if sudo docker ps -a --format '{{.Names}}' | grep -qx 'oxypc-app\|oxypc-db'; then
  echo
  echo "STOP: containers named oxypc-app / oxypc-db already exist on this server."
  echo "Back up and rename or remove them first, for example:"
  echo "  sudo docker exec oxypc-db pg_dump -U oxypc_user -d oxypc_db -Fc > ~/oxypc_before_reinstall.dump"
  echo "  sudo docker stop oxypc-app oxypc-db"
  echo "  sudo docker rename oxypc-app oxypc-app-old; sudo docker rename oxypc-db oxypc-db-old"
  exit 1
fi
if sudo ss -ltn | grep -q ":${PORT}\b"; then
  echo "STOP: port ${PORT} is already in use on this server. Run again with PORT=<free port>."
  exit 1
fi

# --- 2. Code ----------------------------------------------------------------
say "Downloading code ($BRANCH) into $APP_DIR"
sudo mkdir -p "$APP_DIR" && sudo chown "$(id -u):$(id -g)" "$APP_DIR"
if [ -d "$APP_DIR/.git" ]; then
  git -C "$APP_DIR" fetch origin "$BRANCH" && git -C "$APP_DIR" checkout -q "$BRANCH" && git -C "$APP_DIR" reset -q --hard "origin/$BRANCH"
else
  git clone -b "$BRANCH" "$REPO" "$APP_DIR"
fi
cd "$APP_DIR"
echo "Code version: $(git log --oneline -1)"

# --- 3. Database ------------------------------------------------------------
say "Starting the database container (oxypc-db)"
sudo docker network inspect "$NET" >/dev/null 2>&1 || sudo docker network create "$NET" >/dev/null
DBPW="$(openssl rand -hex 16)"
sudo docker run -d --name oxypc-db --network "$NET" --restart unless-stopped \
  -e POSTGRES_USER=oxypc_user -e POSTGRES_PASSWORD="$DBPW" -e POSTGRES_DB=oxypc_db \
  -v "$DB_VOLUME":/var/lib/postgresql/data postgres:17-alpine >/dev/null
until sudo docker exec oxypc-db pg_isready -U oxypc_user >/dev/null 2>&1; do sleep 2; done
sleep 3

# --- 4. Settings file -------------------------------------------------------
say "Writing $APP_DIR/.env"
cat > .env <<EOF
OXYPC_DATABASE_URL=postgresql+asyncpg://oxypc_user:${DBPW}@oxypc-db:5432/oxypc_db
OXYPC_SECRET_KEY=$(openssl rand -hex 32)
OXYPC_API_KEY=$(openssl rand -hex 24)
OXYPC_PORT=${PORT}
OXYPC_HOST=0.0.0.0
EOF
chmod 600 .env
mkdir -p uploads backups static/stress_reports
sudo chown -R 1000:1000 uploads backups static/stress_reports

# --- 5. Data ----------------------------------------------------------------
if [ -n "$DUMP" ]; then
  say "Loading data from $DUMP"
  sudo docker exec -i oxypc-db pg_restore -U oxypc_user -d oxypc_db --no-owner --role=oxypc_user < "$DUMP" || true
  sudo docker exec oxypc-db psql -U oxypc_user -d oxypc_db -c "UPDATE webhooks SET is_active = false;" || true
fi

# --- 6. App -----------------------------------------------------------------
say "Building the app image (takes a few minutes the first time)"
sudo docker build -q -t oxypc-app-new .
say "Starting the app container (oxypc-app) on port $PORT"
sudo docker run -d --name oxypc-app --network "$NET" --restart unless-stopped -p "${PORT}:${PORT}" --env-file "$APP_DIR/.env" \
  -v "$APP_DIR/uploads:/app/uploads" -v "$APP_DIR/backups:/app/backups" -v "$APP_DIR/static/stress_reports:/app/static/stress_reports" \
  --health-cmd "python -c \"import urllib.request;urllib.request.urlopen('http://localhost:${PORT}/health',timeout=3)\"" \
  oxypc-app-new uvicorn main:app --host 0.0.0.0 --port "$PORT" --workers 1 --proxy-headers >/dev/null
for i in $(seq 1 30); do curl -sf "http://localhost:${PORT}/health" >/dev/null && break; sleep 3; done
curl -s "http://localhost:${PORT}/health"; echo

if [ -z "$DUMP" ]; then
  say "Empty database: create the first admin login"
  echo "(Type the admin password at the hidden 'Password' prompt - pressing Enter uses the well-known default.)"
  sudo docker exec -it oxypc-app python setup_db.py
fi

# --- 7. Auto-update ---------------------------------------------------------
if [ "$AUTODEPLOY" = "yes" ]; then
  say "Setting up auto-update from GitHub branch '$BRANCH' (every 2 minutes)"
  sudo git config --global --add safe.directory "$APP_DIR"
  sudo git -C "$APP_DIR" config credential.helper store
  echo "Enter your GitHub username + token once more so the server can update on its own:"
  sudo git -C "$APP_DIR" pull -q origin "$BRANCH" || true
  sudo tee /usr/local/bin/oxypc-testing-deploy.sh >/dev/null <<EOF
#!/bin/bash
# OxyPC auto-deploy: rebuild when GitHub '$BRANCH' has new commits; roll back on failure.
set -e
cd $APP_DIR
git fetch -q origin $BRANCH
[ "\$(git rev-parse HEAD)" = "\$(git rev-parse origin/$BRANCH)" ] && exit 0
echo "\$(date) deploying \$(git rev-parse --short origin/$BRANCH)"
git reset -q --hard origin/$BRANCH
docker tag oxypc-app-new oxypc-app-prev 2>/dev/null || true
docker build -q -t oxypc-app-new .
run() {
  docker rm -f oxypc-app >/dev/null 2>&1 || true
  docker run -d --name oxypc-app --network $NET --restart unless-stopped -p $PORT:$PORT --env-file $APP_DIR/.env \\
    -v $APP_DIR/uploads:/app/uploads -v $APP_DIR/backups:/app/backups -v $APP_DIR/static/stress_reports:/app/static/stress_reports \\
    --health-cmd "python -c \\"import urllib.request;urllib.request.urlopen('http://localhost:$PORT/health',timeout=3)\\"" \\
    "\$1" uvicorn main:app --host 0.0.0.0 --port $PORT --workers 1 --proxy-headers >/dev/null
}
run oxypc-app-new
for i in \$(seq 1 30); do curl -sf http://localhost:$PORT/health >/dev/null && { echo "\$(date) OK"; exit 0; }; sleep 3; done
echo "\$(date) new version failed health check - rolling back"; run oxypc-app-prev; exit 1
EOF
  sudo chmod +x /usr/local/bin/oxypc-testing-deploy.sh
  sudo tee /etc/systemd/system/oxypc-testing-deploy.service >/dev/null <<'EOF'
[Unit]
Description=OxyPC auto-deploy
[Service]
Type=oneshot
Environment=HOME=/root
ExecStart=/usr/local/bin/oxypc-testing-deploy.sh
EOF
  sudo tee /etc/systemd/system/oxypc-testing-deploy.timer >/dev/null <<'EOF'
[Unit]
Description=Check GitHub for new OxyPC code every 2 minutes
[Timer]
OnBootSec=2min
OnUnitActiveSec=2min
[Install]
WantedBy=timers.target
EOF
  sudo systemctl daemon-reload
  sudo systemctl enable --now oxypc-testing-deploy.timer
fi

say "DONE"
IP="$(hostname -I | awk '{print $1}')"
echo "Open:  http://${IP}:${PORT}   (or the server's office address)"
echo "Logs:  sudo docker logs -f oxypc-app"
OXY_EMBED_END_3
}

find_pgbin() {
  PGBIN=""
  local d
  for d in "$(dirname "$(command -v pg_ctl 2>/dev/null)" 2>/dev/null)" \
           /opt/homebrew/opt/postgresql@1{8,7,6,5}/bin /usr/local/opt/postgresql@1{8,7,6,5}/bin \
           /opt/homebrew/opt/postgresql/bin /usr/local/opt/postgresql/bin \
           /Applications/Postgres.app/Contents/Versions/latest/bin; do
    [ -n "$d" ] && [ -x "$d/pg_ctl" ] && { PGBIN="$d"; return 0; }
  done
  return 1
}

find_python() {
  PY=""
  local c
  for c in python3.12 python3.13 python3.11 python3; do
    command -v $c >/dev/null && $c -c 'import sys; sys.exit(0 if sys.version_info>=(3,11) else 1)' 2>/dev/null && { PY=$c; return 0; }
  done
  return 1
}

app_running() { lsof -ti tcp:8001 -sTCP:LISTEN >/dev/null 2>&1; }

is_setup() { [ -x "$APP/venv/bin/python" ] && [ -f "$PGDATA/PG_VERSION" ] && [ -f "$APP/.env" ]; }

need_setup() {
  is_setup && return 0
  echo
  echo "  Staging is not set up on this Mac yet. Use 9 (One-time setup): 1, then 2"
  echo "  (or 3 if you have a backup zip)."
  return 1
}

db_up() {
  find_pgbin || { fail "PostgreSQL is not installed - use 9 - 1."; return 1; }
  "$PGBIN/pg_isready" -h localhost -p $PORT -q && return 0
  echo "  Starting the staging database (port $PORT)..."
  "$PGBIN/pg_ctl" -D "$PGDATA" -l "$ROOT/pgdata.log" -o "-p $PORT -k /tmp" -w start >/dev/null \
    || { fail "The staging database would not start. See $ROOT/pgdata.log"; return 1; }
}

# DBUSER / DB / DBPASS from app/.env
read_env_db() {
  local url rest creds hostpart raw
  url="$(grep -E '^OXYPC_DATABASE_URL=' "$APP/.env" | head -1 | cut -d= -f2- | tr -d '\r')"
  rest="${url#*://}"; creds="${rest%%@*}"; hostpart="${rest#*@}"
  DBUSER="${creds%%:*}"; raw="${creds#*:}"; [ "$raw" = "$creds" ] && raw=""
  DB="${hostpart#*/}"; DB="${DB%%\?*}"
  DBPASS="$(python3 -c 'import sys,urllib.parse;print(urllib.parse.unquote(sys.argv[1]))' "$raw" 2>/dev/null || echo "$raw")"
  [ -n "$DBUSER" ] && [ -n "$DB" ] || { fail "Could not read the database from app/.env"; return 1; }
  case "$DB" in *staging*) ;; *) fail "app/.env points at '$DB', not a staging database - refusing."; return 1;; esac
}

super_psql() {
  export PGPASSWORD="$(sed 's/.*: //' "$SUPERFILE" | tr -d '\r\n ')"
  PSQL=("$PGBIN/psql" -U postgres -h localhost -p $PORT)
}

reload_or_hint() {
  if app_running; then touch "$APP/main.py"; ok "Staging reloaded - open http://localhost:8001 (Cmd+Shift+R)"
  else ok "Start staging with option 1"; fi
}

# ---------------------------------------------------------------------------
# 1  Start
update_code() {
  ( cd "$APP" || exit 0
    BR="$(git rev-parse --abbrev-ref HEAD)"
    OLDREQ="$(git rev-parse HEAD:requirements.txt 2>/dev/null)"
    echo; echo "  Getting the latest code from GitHub ($BR)..."
    git fetch origin "$BR" || { echo "  Could not reach GitHub - using the code already here."; exit 0; }
    HOLD=""
    while IFS= read -r f; do [ -n "$f" ] && ! git diff --quiet "origin/$BR" -- "$f" && HOLD=1; done < <(git diff --name-only HEAD)
    while IFS= read -r f; do [ -n "$f" ] && ! git cat-file -e "origin/$BR:$f" 2>/dev/null && HOLD=1; done < <(git ls-files --others --exclude-standard)
    if [ -n "$HOLD" ]; then
      echo "  Test changes here are not on GitHub yet, so they are kept and the"
      echo "  update is skipped this time. Once they are pushed, the next run updates."
      exit 0
    fi
    git reset -q --hard "origin/$BR" || { echo "  Update failed - using the code already here."; exit 0; }
    NEWREQ="$(git rev-parse HEAD:requirements.txt 2>/dev/null)"
    if [ "$OLDREQ" != "$NEWREQ" ]; then
      echo "  New Python packages needed - installing..."
      venv/bin/python -m pip install -q -r requirements.txt
    fi
    echo "  Code is now at:"; git log -1 --format="    %h  %s  (%cr)"
  )
}

serve() {
  need_setup || { read -r -p "Press Enter to close " _; exit 1; }
  db_up || { read -r -p "Press Enter to close " _; exit 1; }
  cd "$APP" || exit 1
  printf '\033]0;OxyPC STAGING server (port 8001)\007'
  echo "================================================"
  echo "  OxyPC Inventory - STAGING      http://localhost:8001"
  echo "  Keep this window open. Code changes load by themselves."
  echo "  To stop: close this window, or option 3 in the launcher."
  echo "================================================"
  venv/bin/python -m uvicorn main:app --host 0.0.0.0 --port 8001 --reload \
    --reload-exclude venv --reload-exclude uploads --reload-exclude __pycache__
  echo; echo "Staging app stopped."
  read -r -p "Press Enter to close " _
}

open_server_window() {
  osascript -e "tell application \"Terminal\" to do script \"'$SELF' serve\"" >/dev/null 2>&1 \
    || { echo "  Could not open a new Terminal window - starting here instead."; serve; return; }
}

do_start() {   # code as it is here; U gets GitHub's latest
  need_setup || return
  if app_running; then
    echo; echo "  Staging is already running - it reloads changed code by itself."
    echo "  Open http://localhost:8001 and press Cmd+Shift+R."
    return
  fi
  open_server_window
  echo; echo "  Staging is starting in its own Terminal window - keep that window open."
  sleep 6; open "http://localhost:8001"
}

do_auto() {
  need_setup || exit 1
  app_running && exit 0
  serve
}

# ---------------------------------------------------------------------------
# 3  Stop
do_stop() {
  echo; echo "  Stopping the staging app..."
  local pids; pids="$(lsof -ti tcp:8001 2>/dev/null)"; [ -n "$pids" ] && kill $pids 2>/dev/null
  pkill -f "uvicorn main:app --host 0.0.0.0 --port 8001" 2>/dev/null
  if find_pgbin && [ -f "$PGDATA/PG_VERSION" ]; then
    echo "  Stopping the staging database..."
    "$PGBIN/pg_ctl" -D "$PGDATA" -m fast stop >/dev/null 2>&1
  fi
  echo "  Done."
}

# ---------------------------------------------------------------------------
# 2 / 7  Copy data between Production, the Staging server and this Mac
retry() { # retry up to 3 times only when ssh/scp could not connect (exit 255)
  local i rc
  for i in 1 2 3; do "$@"; rc=$?; [ $rc -eq 0 ] && return 0; [ $rc -ne 255 ] && return $rc
    [ $i -lt 3 ] && { echo "    Did not connect - trying again ($((i+1))/3)"; sleep 3; }
  done; return $rc
}

load_dump_local() { # $1 = folder with db.dump and files/
  local work="$1"
  read_env_db || return 1
  db_up || return 1
  super_psql
  step "Loading into this Mac's staging database"
  "${PSQL[@]}" -q -c "DROP DATABASE IF EXISTS \"$DB\" WITH (FORCE);"
  "${PSQL[@]}" -q -c "CREATE DATABASE \"$DB\" OWNER \"$DBUSER\" ENCODING 'UTF8' TEMPLATE template0;" || { unset PGPASSWORD; fail "Could not recreate the staging database."; return 1; }
  "$PGBIN/pg_restore" -U postgres -h localhost -p $PORT -d "$DB" --no-owner --no-acl --role="$DBUSER" "$work/db.dump" 2>&1 \
    | grep -i "error" | grep -v -E "transaction_timeout" | head -15 | sed 's/^/    /'
  "${PSQL[@]}" -d "$DB" -q -c "DO \$\$ BEGIN IF to_regclass('public.webhooks') IS NOT NULL THEN UPDATE webhooks SET is_active = false; END IF; END \$\$;"
  "${PSQL[@]}" -d "$DB" -q -c "ANALYZE;"
  local t n
  for t in users lots devices sales; do n="$("${PSQL[@]}" -d "$DB" -tAc "SELECT count(*) FROM $t" 2>/dev/null)"; printf "    %-8s %s\n" "$t" "${n:-n/a}"; done
  unset PGPASSWORD
  ok "Database loaded (outbound webhooks switched off in staging)"
  local d
  for d in uploads static/stress_reports private_uploads; do
    mkdir -p "$APP/$d"
    [ -d "$work/files/$d" ] && rsync -a --delete --exclude .gitkeep "$work/files/$d/" "$APP/$d/"
    ok "$d : $(find "$APP/$d" -type f | wc -l | tr -d ' ') files"
  done
}

do_sync() { # $1 = preset choice (optional)
  command -v ssh >/dev/null || { fail "ssh is not available."; return; }
  local choice="$1" from to tolocal srcl dstl
  if [ -z "$choice" ]; then
    echo
    echo "  Copy data + attachments between servers (code moves with push, not here)"
    echo "   1  Production  ->  Staging server"
    echo "   2  Staging     ->  Production          (overwrites the REAL data)"
    echo "   3  Production  ->  Staging server + this Mac"
    echo "   4  Staging     ->  Production + this Mac  (overwrites the REAL data)"
    echo "   5  Production  ->  this Mac only"
    echo "   0  Cancel"
    read -r -p "  Choose: " choice
  fi
  case "$choice" in
    1) from=production; to=staging;    tolocal="" ;;
    2) from=staging;    to=production; tolocal="" ;;
    3) from=production; to=staging;    tolocal=1 ;;
    4) from=staging;    to=production; tolocal=1 ;;
    5) from=production; to="";         tolocal=1 ;;
    *) echo "  Cancelled. Nothing changed."; return ;;
  esac
  [ -n "$tolocal" ] && { need_setup || return; }
  if [ "$from" = production ]; then srcl="$PROD_LOGIN"; else srcl="$STAG_LOGIN"; fi
  if [ "$to" = production ]; then dstl="$PROD_LOGIN"; elif [ "$to" = staging ]; then dstl="$STAG_LOGIN"; fi
  echo
  echo "  Copy FROM : $from ($srcl) - only read, not changed"
  echo "  Copy TO   : ${to:+$to ($dstl)}${to:+${tolocal:+ and }}${tolocal:+this Mac}"
  echo "  This REPLACES all data and attachments there (a server is backed up on itself first)."
  if [ "$to" = production ]; then
    echo
    echo "  WARNING: PRODUCTION's real data will be replaced with Staging's data."
    echo "  Anything entered on app.oxypc.com that is not in Staging will be gone"
    echo "  (it stays only in the backup file on DRServer2). app.oxypc.com is offline 2-3 minutes."
    read -r -p "  Type OVERWRITE PRODUCTION to continue: " ans
    [ "$ans" = "OVERWRITE PRODUCTION" ] || { echo "  Cancelled. Nothing changed."; return; }
  else
    read -r -p "  Type YES to continue: " ans
    [ "$ans" = "YES" ] || { echo "  Cancelled. Nothing changed."; return; }
  fi
  local stamp remote bundle b64 name
  stamp="$(date +%Y%m%d_%H%M)"; remote="/tmp/oxypc_sync_$stamp.tgz"
  mkdir -p "$DLDIR"; bundle="$DLDIR/oxypc_sync_${from}_$stamp.tgz"
  b64="$(tr -d '\r' < "$TMPD/oxypc_server_export.sh" | base64 | tr -d '\n')"
  step "Making a copy on $from - database + attachments (type that server's password)"
  retry ssh -t "$srcl" "echo $b64 | base64 -d > /tmp/oxypc_server_export.sh && bash /tmp/oxypc_server_export.sh $stamp" || { fail "Copy on $from failed. Nothing changed."; return; }
  step "Downloading the copy (same password again)"
  retry scp "$srcl:$remote" "$bundle" || { fail "Download failed. Nothing changed."; return; }
  [ "$(stat -f%z "$bundle" 2>/dev/null || echo 0)" -gt 1000000 ] || { fail "Copy is too small: $bundle"; return; }
  ok "Copy ready: $(basename "$bundle") ($(du -h "$bundle" | cut -f1))"
  if [ -n "$to" ]; then
    step "Uploading to $to (type that server's password)"
    retry scp "$bundle" "$TMPD/oxypc_server_restore.sh" "$dstl:~/" || { fail "Could not reach $to. Nothing changed there."; return; }
    step "Loading into $to (same password again)"
    name="$(basename "$bundle")"
    retry ssh -t "$dstl" "sed -i 's/\r$//' ~/oxypc_server_restore.sh && bash ~/oxypc_server_restore.sh ~/$name $to" || { fail "Loading into $to did not finish - see above."; return; }
  fi
  if [ -n "$tolocal" ]; then
    local work="$DLDIR/sync_work"
    rm -rf "$work"; mkdir -p "$work"
    tar -xzf "$bundle" -C "$work" && [ -f "$work/db.dump" ] || { fail "Could not open the copy."; return; }
    load_dump_local "$work" || return
    rm -rf "$work"
    reload_or_hint
  fi
  echo; echo "  DONE. Sign in with the usernames and passwords from $from."
}

# ---------------------------------------------------------------------------
# 5  Backup zip
kit_dir() {
  if [ -d "$ROOT/backup_kit" ]; then echo "$ROOT/backup_kit"; else echo "$APP/local_setup/backup_kit"; fi
}

do_backup() {
  need_setup || return
  read_env_db || return
  db_up || return
  local kit stamp work zip
  kit="$(kit_dir)"
  [ -f "$kit/make_zip.py" ] || { fail "backup_kit not found (needs the latest code)."; return; }
  stamp="$(date +%Y-%m-%d_%H%M)"; mkdir -p "$BACKUPS"
  work="$BACKUPS/_building_$stamp"; zip="$BACKUPS/OxyPC_Staging_Backup_$stamp.zip"
  mkdir -p "$work"
  echo "1/4  Exporting database $DB ..."
  PGPASSWORD="$DBPASS" "$PGBIN/pg_dump" -h localhost -p $PORT -U "$DBUSER" -d "$DB" --no-owner --no-acl -Fp -f "$work/database.sql" \
    || { rm -rf "$work"; fail "pg_dump failed"; return; }
  echo "2/4  Copying uploaded files ..."
  [ -d "$APP/uploads" ] && rsync -a "$APP/uploads/" "$work/uploads/"
  echo "3/4  Copying code ..."
  rsync -a --exclude venv --exclude .venv --exclude .git --exclude __pycache__ --exclude node_modules \
    --exclude uploads --exclude .pytest_cache --exclude '*.pyc' "$APP/" "$work/code/"
  echo "4/4  Adding restore files ..."
  local f
  for f in RESTORE_ON_WINDOWS.bat RESTORE_ON_MAC.command UPDATE_CODE_FROM_GITHUB.command LOAD_PRODUCTION_BACKUP.command README_RESTORE.txt; do
    [ -f "$kit/$f" ] && cp "$kit/$f" "$work/"
  done
  mkdir -p "$work/staging_scripts/backup_kit"
  cp "$kit/"* "$work/staging_scripts/backup_kit/"
  cp "$SELF" "$work/staging_scripts/OxyPC_Staging.command"
  [ -f "$APP/local_setup/windows/OxyPC_Staging.bat" ] && cp "$APP/local_setup/windows/OxyPC_Staging.bat" "$work/staging_scripts/"
  {
    echo "made_at=$(date '+%Y-%m-%d %H:%M')"; echo "made_on=$(scutil --get ComputerName 2>/dev/null || hostname)"
    echo "database=$DB"; echo "commit=$(git -C "$APP" rev-parse HEAD 2>/dev/null)"
    echo "commit_short=$(git -C "$APP" rev-parse --short HEAD 2>/dev/null)"; echo "commit_subject=$(git -C "$APP" log -1 --format=%s 2>/dev/null)"
  } > "$work/backup_info.txt"
  echo "Zipping ..."
  "$APP/venv/bin/python" "$kit/make_zip.py" "$work" "$zip"; local rc=$?
  rm -rf "$work"
  [ $rc -eq 0 ] || { fail "Building the zip failed."; return; }
  echo; echo "  DONE - $zip ($(du -h "$zip" | cut -f1))"
  echo "  To restore on another PC/Mac: copy this ONE zip there and use 9 - 3 in the launcher."
}

# ---------------------------------------------------------------------------
# 6  Load a downloaded production backup (oxypc_*.sql.gz)
do_load_backup() {
  need_setup || return
  local gz; gz="$(ls -t "$ROOT"/oxypc_*.sql.gz "$HOME"/Downloads/oxypc_*.sql.gz 2>/dev/null | head -1)"
  [ -n "$gz" ] || { fail "No oxypc_*.sql.gz in Downloads. Download one from production (Admin > Users > Backups) first."; return; }
  read_env_db || return
  echo
  echo "  Backup : $(basename "$gz")  ($(du -h "$gz" | cut -f1))  from $(dirname "$gz")"
  echo "  Into   : staging database $DB on this Mac (port $PORT)"
  echo "  All current STAGING data on this Mac will be replaced. Production is not touched."
  read -r -p "  Type YES to continue: " ans
  [ "$ans" = "YES" ] || { echo "  Cancelled. Nothing changed."; return; }
  gzip -t "$gz" 2>/dev/null || { fail "$(basename "$gz") is incomplete or damaged - download it again."; return; }
  db_up || return
  super_psql
  step "Recreating empty staging database"
  "${PSQL[@]}" -q -c "DROP DATABASE IF EXISTS \"$DB\" WITH (FORCE);"
  "${PSQL[@]}" -q -c "CREATE DATABASE \"$DB\" OWNER \"$DBUSER\" ENCODING 'UTF8' TEMPLATE template0;" || { unset PGPASSWORD; fail "Could not create the staging database."; return; }
  step "Loading the backup (a few minutes)"
  local log="$ROOT/load_backup_log.txt"
  gzip -dc "$gz" | grep -v -E '^\\(un)?restrict ' | \
    "${PSQL[@]}" -d "$DB" -q -v ON_ERROR_STOP=0 -c "SET ROLE \"$DBUSER\";" -f - > "$log" 2>&1
  grep "ERROR" "$log" | grep -v -E "role .* does not exist|must be able to SET ROLE|must be owner of|transaction_timeout" | head -15 | sed 's/^/    /'
  "${PSQL[@]}" -d "$DB" -q -c "DO \$\$ BEGIN IF to_regclass('public.webhooks') IS NOT NULL THEN UPDATE webhooks SET is_active = false; END IF; END \$\$;"
  "${PSQL[@]}" -d "$DB" -q -c "ANALYZE;"
  local t n
  for t in users lots devices sales; do n="$("${PSQL[@]}" -d "$DB" -tAc "SELECT count(*) FROM $t" 2>/dev/null)"; printf "    %-8s %s\n" "$t" "${n:-n/a}"; done
  unset PGPASSWORD
  ok "Loaded (details in load_backup_log.txt; outbound webhooks off)"
  reload_or_hint
  echo "  Sign in with your PRODUCTION username and password."
}

# ---------------------------------------------------------------------------
# 8  Auto-start at login (a Login Item that runs this launcher with "auto")
autostart_on() {
  osascript -e 'tell application "System Events" to get the path of every login item' 2>/dev/null | grep -qF "$AUTOSTART_FILE"
}

do_autostart() {
  if autostart_on; then
    osascript -e "tell application \"System Events\" to delete (every login item whose path is \"$AUTOSTART_FILE\")" >/dev/null 2>&1
    rm -f "$AUTOSTART_FILE"
    echo; echo "  Auto-start is now OFF."
    return
  fi
  mkdir -p "$ROOT"
  printf '#!/bin/bash\nexec "%s" auto\n' "$SELF" > "$AUTOSTART_FILE"; chmod +x "$AUTOSTART_FILE"
  if osascript -e "tell application \"System Events\" to make login item at end with properties {path:\"$AUTOSTART_FILE\", hidden:false}" >/dev/null 2>&1; then
    echo; echo "  Auto-start is now ON. When you log in, staging starts"
    echo "  in a Terminal window. (macOS may ask once to let Terminal control System Events.)"
    echo "  If you move this launcher, turn auto-start OFF and ON again."
  else
    rm -f "$AUTOSTART_FILE"; fail "macOS did not allow adding the login item (System Settings > Privacy & Security > Automation)."
  fi
}

# ---------------------------------------------------------------------------
# 9  One-time setup
do_install_programs() {
  echo; echo "  Checking the programs staging needs..."
  local todo=()
  if command -v git >/dev/null && git --version >/dev/null 2>&1; then ok "Git"; else warn "MISSING  Git (Apple command line tools)"; fi
  if find_python; then ok "Python 3.11+ ($PY)"; else warn "MISSING  Python 3.12"; todo+=(python@3.12); fi
  if find_pgbin; then ok "PostgreSQL ($PGBIN)"; else warn "MISSING  PostgreSQL"; todo+=(postgresql@18); fi
  if command -v node >/dev/null; then ok "Node.js (only for Claude Code)"; else warn "MISSING  Node.js (only for Claude Code)"; todo+=(node); fi
  if ! (command -v git >/dev/null && git --version >/dev/null 2>&1); then
    echo; echo "  Installing Apple's command line tools (includes Git) - a macOS window opens; click Install."
    xcode-select --install 2>/dev/null
    echo "  When it finishes, run 9 - 1 again."
    return
  fi
  [ ${#todo[@]} -eq 0 ] && { echo; echo "  Everything needed is installed."; return; }
  local BREW; BREW="$(command -v brew || ls /opt/homebrew/bin/brew /usr/local/bin/brew 2>/dev/null | head -1)"
  if [ -z "$BREW" ]; then
    echo; echo "  Homebrew (the Mac installer) is needed first."
    read -r -p "  Type Y to install Homebrew now (it asks for your Mac password): " a
    [[ "$a" =~ ^[Yy] ]] || return
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
    BREW="$(ls /opt/homebrew/bin/brew /usr/local/bin/brew 2>/dev/null | head -1)"
    [ -n "$BREW" ] || { fail "Homebrew did not install."; return; }
  fi
  echo; echo "  Will download and install: ${todo[*]}"
  read -r -p "  Type Y to install them: " a
  [[ "$a" =~ ^[Yy] ]] || { echo "  Nothing installed."; return; }
  local p
  for p in "${todo[@]}"; do
    step "Installing $p"
    if ! "$BREW" install "$p"; then
      [ "$p" = postgresql@18 ] && { echo "    Trying postgresql@17 instead"; "$BREW" install postgresql@17 || warn "PostgreSQL did not install."; } || warn "$p did not install."
    fi
  done
  echo; echo "  Done. Next: 9 - 2 (fresh install from GitHub) or 9 - 3 (from a backup zip)."
}

do_fresh_install() {
  echo
  echo "  Fresh staging install from GitHub"
  echo "  Folder : $ROOT"
  echo "  Result : empty database + your own admin login. Use option 2 later for production data."
  read -r -p "  Type YES to continue: " ans
  [ "$ans" = "YES" ] || { echo "  Cancelled. Nothing changed."; return; }
  command -v git >/dev/null || { fail "Git is missing - use 9 - 1 first."; return; }
  find_python || { fail "Python 3.11+ is missing - use 9 - 1 first."; return; }
  find_pgbin || { fail "PostgreSQL is missing - use 9 - 1 first."; return; }
  mkdir -p "$ROOT"
  step "Code"
  if [ -f "$APP/main.py" ]; then ok "Code already in $APP - kept as it is"
  else
    [ -d "$APP" ] && [ -n "$(ls -A "$APP" 2>/dev/null)" ] && { fail "$APP exists but is not the app. Move it away first."; return; }
    read -r -p "  GitHub branch [staging]: " br; br="${br:-staging}"
    git clone -b "$br" "$REPO" "$APP" || { fail "Could not download the code. Check the internet and your GitHub sign-in."; return; }
    ok "Downloaded branch $br"
  fi
  step "Python packages (a few minutes the first time)"
  [ -x "$APP/venv/bin/python" ] || $PY -m venv "$APP/venv" || { fail "Could not create the Python environment."; return; }
  "$APP/venv/bin/python" -m pip install -q --upgrade pip
  "$APP/venv/bin/python" -m pip install -q -r "$APP/requirements.txt" || { fail "pip install failed - check the internet."; return; }
  shasum "$APP/requirements.txt" | cut -d' ' -f1 > "$APP/venv/.requirements_hash"
  ok "Ready"
  step "Staging database (port $PORT)"
  if [ ! -f "$PGDATA/PG_VERSION" ]; then
    local super pwf; super="$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 24)"
    pwf="$(mktemp)"; printf '%s' "$super" > "$pwf"
    "$PGBIN/initdb" -D "$PGDATA" -U postgres --pwfile="$pwf" -A scram-sha-256 -E UTF8 >/dev/null; local rc=$?
    rm -f "$pwf"; [ $rc -eq 0 ] || { fail "initdb failed"; return; }
    echo "postgres superuser password for STAGING db only (port $PORT): $super" > "$SUPERFILE"; chmod 600 "$SUPERFILE"
    ok "New database folder $PGDATA"
  fi
  db_up || return
  [ -f "$SUPERFILE" ] || { fail "staging_db_superuser_password.txt is missing."; return; }
  super_psql
  if [ -f "$APP/.env" ]; then ok "app/.env already exists - kept as it is"
  else
    local dbpass; dbpass="$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 24)"
    if [ "$("${PSQL[@]}" -tAc "SELECT 1 FROM pg_roles WHERE rolname='oxypc_staging'")" = "1" ]; then
      "${PSQL[@]}" -q -c "ALTER ROLE oxypc_staging LOGIN PASSWORD '$dbpass';"
    else "${PSQL[@]}" -q -c "CREATE ROLE oxypc_staging LOGIN PASSWORD '$dbpass';"; fi
    [ "$("${PSQL[@]}" -tAc "SELECT 1 FROM pg_database WHERE datname='oxypc_staging'")" = "1" ] || \
      "${PSQL[@]}" -q -c "CREATE DATABASE oxypc_staging OWNER oxypc_staging ENCODING 'UTF8' TEMPLATE template0;" || { unset PGPASSWORD; fail "Could not create the database."; return; }
    {
      echo "# This Mac's staging settings - made by OxyPC_Staging.command. Never commit this file."
      echo "OXYPC_DATABASE_URL=postgresql+asyncpg://oxypc_staging:$dbpass@localhost:$PORT/oxypc_staging"
      echo "OXYPC_SECRET_KEY=$(openssl rand -hex 32)"
      echo "OXYPC_API_KEY=$(openssl rand -hex 24)"
      echo "OXYPC_HOST=0.0.0.0"
      echo "OXYPC_PORT=8001"
      echo "OXYPC_COOKIE_SECURE=0"
    } > "$APP/.env"; chmod 600 "$APP/.env"
    ok "Database oxypc_staging and app/.env created"
  fi
  unset PGPASSWORD
  step "Creating tables and the first admin login (you choose the password)"
  ( cd "$APP" && venv/bin/python setup_db.py ) || { fail "Database setup did not finish - see above."; return; }
  [ "$SELF" != "$ROOT/OxyPC_Staging.command" ] && [ ! -f "$ROOT/OxyPC_Staging.command" ] && cp "$SELF" "$ROOT/OxyPC_Staging.command" && ok "Launcher copied to $ROOT"
  echo; echo "  DONE. Pick 1 to start staging, then sign in with the admin login you just made."
}

do_new_mac_from_backup() {
  local zip p
  zip="$(ls -t "$BACKUPS"/OxyPC_Staging_Backup_*.zip "$HOME"/Downloads/OxyPC_Staging_Backup_*.zip 2>/dev/null | head -1)"
  echo
  if [ -n "$zip" ]; then
    echo "  Newest backup found: $zip ($(du -h "$zip" | cut -f1))"
    read -r -p "  Press Enter to use it, or drag another backup zip here: " p
  else
    read -r -p "  Drag the backup zip (OxyPC_Staging_Backup_*.zip) here and press Enter: " p
  fi
  p="${p%\"}"; p="${p#\"}"; p="${p%\'}"; p="${p#\'}"; p="${p% }"
  [ -n "$p" ] && zip="$p"
  [ -f "$zip" ] || { fail "No backup zip chosen. Nothing changed."; return; }
  local work; work="$(mktemp -d)"
  step "Unzipping (a minute)"
  unzip -q "$zip" -d "$work" || { rm -rf "$work"; fail "Could not unzip."; return; }
  local restore; restore="$(find "$work" -name RESTORE_ON_MAC.command | head -1)"
  [ -n "$restore" ] || { rm -rf "$work"; fail "This zip has no RESTORE_ON_MAC.command - it is not a staging backup."; return; }
  mkdir -p "$ROOT"
  [ -f "$ROOT/OxyPC_Staging.command" ] || cp "$SELF" "$ROOT/OxyPC_Staging.command"
  step "Running the restore from the backup (it asks you to type YES, then starts staging here)"
  bash "$restore"
  rm -rf "$work"
}

do_server_install() {
  command -v ssh >/dev/null || { fail "ssh is not available."; return; }
  echo
  echo "  Install / reinstall OxyPC on a Linux server (Docker)"
  echo "  On the server: installs Docker if missing, downloads the code into /opt/oxypc,"
  echo "  starts the oxypc-db and oxypc-app containers, optional 2-minute auto-update."
  read -r -p "  Server login, for example ciuser@172.16.20.28: " login
  [[ "$login" =~ ^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+$ ]] || { fail "That is not a login like user@server. Nothing changed."; return; }
  read -r -p "  Port people will open in the browser [8002]: " port; port="${port:-8002}"
  [[ "$port" =~ ^[0-9]{2,5}$ ]] || { fail "Port must be a number."; return; }
  read -r -p "  GitHub branch: staging (= app.oxypc.com code) or main [staging]: " branch; branch="${branch:-staging}"
  [ "$branch" = staging ] || [ "$branch" = main ] || { fail "Branch must be staging or main."; return; }
  read -r -p "  Auto-update from GitHub every 2 minutes? [Y/n]: " a; local auto=yes; [[ "$a" =~ ^[Nn] ]] && auto=no
  echo "  Server: $login   Port: $port   Branch: $branch   Auto-update: $auto"
  read -r -p "  Type YES to continue: " ans; [ "$ans" = YES ] || { echo "  Cancelled."; return; }
  step "Sending the install script (type the SERVER password)"
  scp "$TMPD/oxypc-docker-install.sh" "$login:~/oxypc-docker-install.sh" || { fail "Could not copy to the server."; return; }
  step "Installing on the server (same password again; sudo may ask too)"
  ssh -t "$login" "sed -i 's/\r$//' ~/oxypc-docker-install.sh && chmod +x ~/oxypc-docker-install.sh && PORT=$port BRANCH=$branch AUTODEPLOY=$auto ~/oxypc-docker-install.sh" \
    || { fail "The install did not finish - see above."; return; }
  echo; echo "  DONE. Open http://<server address>:$port"
}

setup_menu() {
  while true; do
    clear
    echo
    echo "  ==========================================================="
    echo "    ONE-TIME SETUP (Mac)"
    echo "  ==========================================================="
    echo "     1  Install missing programs  (Git, Python 3.12, PostgreSQL, Node.js)"
    echo "     2  Fresh install from GitHub  (empty database, no backup needed)"
    echo "     3  Set up staging on this Mac from a backup zip"
    echo "     4  Install / reinstall the app on a Linux server  (Docker)"
    echo "     0  Back"
    echo "  ==========================================================="
    read -r -n 1 -p "    Pick one: " k; echo
    case "$k" in
      1) do_install_programs; pause ;;
      2) do_fresh_install; pause ;;
      3) do_new_mac_from_backup; pause ;;
      4) do_server_install; pause ;;
      0|"") return ;;
    esac
  done
}

# ---------------------------------------------------------------------------
# C  Claude Code on FreeLLMAPI (key kept in the macOS Keychain)
do_claude() {
  local url="" p code key
  echo "Looking for FreeLLMAPI..."
  for p in 31415 31416 31417 31418 31419 31420 3001; do
    code="$(curl -s -o /dev/null -m 3 -w '%{http_code}' "http://127.0.0.1:$p/v1/models" 2>/dev/null)"
    [ -n "$code" ] && [ "$code" != "000" ] && { url="http://127.0.0.1:$p"; break; }
  done
  [ -n "$url" ] || { echo "  FreeLLMAPI is not running. Open the FreeLLMAPI app, wait for its dashboard, then pick C again."; return; }
  echo "Found FreeLLMAPI at $url"
  command -v npx >/dev/null || { echo "  Node.js is not installed. Use 9 - 1, then pick C again."; return; }
  if ! command -v claude >/dev/null; then
    echo "  Claude Code is not installed. Installing it now with npm..."
    npm install -g @anthropic-ai/claude-code || { echo "  Claude Code install failed."; return; }
  fi
  key="${FREELLMAPI_API_KEY:-$(security find-generic-password -a "$USER" -s FREELLMAPI_API_KEY -w 2>/dev/null)}"
  if [ -z "$key" ]; then
    echo "  Paste your FreeLLMAPI unified key (dashboard - Keys page, starts with freellmapi-)"
    read -r -s -p "  Key: " key; echo
    [ -n "$key" ] || { echo "  No key entered."; return; }
    security add-generic-password -U -a "$USER" -s FREELLMAPI_API_KEY -w "$key" 2>/dev/null
  fi
  [ -d "$APP" ] || { echo "  App folder not found: $APP"; return; }
  echo; echo "Starting Claude Code in $APP on free models. Type /resume to reopen an earlier chat."; echo
  ( cd "$APP" && FREELLMAPI_API_KEY="$key" FREELLMAPI_URL="$url" npx -y freellmapi@0.8.2 launch )
}

# ---------------------------------------------------------------------------
main_menu() {
  while true; do
    clear
    local s_app=stopped s_db=stopped s_auto=OFF s_code=- s_sync="not recorded yet"
    [ -f "$ROOT/last_claude_sync.txt" ] && s_sync="$(head -1 "$ROOT/last_claude_sync.txt" | tr -d '\r')"
    app_running && s_app=RUNNING
    find_pgbin && [ -f "$PGDATA/PG_VERSION" ] && "$PGBIN/pg_isready" -h localhost -p $PORT -q 2>/dev/null && s_db=RUNNING
    autostart_on && s_auto=ON
    [ -d "$APP/.git" ] && s_code="$(git -C "$APP" log -1 --format='%h  %cr' 2>/dev/null)"
    echo
    echo "  ==========================================================="
    echo "    OxyPC STAGING  (this Mac)         http://localhost:8001"
    echo "  ==========================================================="
    echo "    App: $s_app    Database: $s_db    Auto-start: $s_auto"
    echo "    Code: $s_code"
    echo "    Last synced from Claude: $s_sync"
    echo "  -----------------------------------------------------------"
    echo "    EVERY DAY"
    echo "     1  Start staging  (code as it is on this Mac)"
    echo "     2  Copy live data from PRODUCTION to this Mac"
    echo "     3  Stop staging  (app + database)"
    echo "     4  Open staging in the browser"
    echo
    echo "    DATA"
    echo "     5  Back up staging  (one zip: database + uploads + code)"
    echo "     6  Load a downloaded backup file  (oxypc_*.sql.gz)"
    echo "     7  Copy data between servers  (Production / Staging server / this Mac)"
    echo
    echo "    SETTINGS AND ONE-TIME SETUP"
    echo "     8  Auto-start when you log in  (now $s_auto)"
    echo "     9  One-time setup  (install programs, fresh install, new Mac, server...)"
    echo "     U  Get the latest code from GitHub  (only when you want it)"
    echo "     C  Open Claude Code  (free tokens)"
    echo "     0  Exit"
    echo "  ==========================================================="
    read -r -n 1 -p "    Pick one: " k; echo
    case "$k" in
      1) do_start; pause ;;
      2) do_sync 5; pause ;;
      3) do_stop; pause ;;
      4) open "http://localhost:8001" ;;
      5) do_backup; pause ;;
      6) do_load_backup; pause ;;
      7) do_sync; pause ;;
      8) do_autostart; pause ;;
      9) setup_menu ;;
      c|C) do_claude; pause ;;
      u|U) need_setup && update_code; pause ;;
      0) exit 0 ;;
    esac
  done
}

write_helpers
case "$1" in
  serve) serve ;;
  auto)  do_auto ;;
  *)     main_menu ;;
esac
