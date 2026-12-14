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
