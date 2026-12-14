#!/bin/bash
# ============================================================================
#  OxyPC STAGING - restore code + database + uploads from THIS backup folder
#  Double-click RESTORE_ON_MAC.command inside the unzipped backup folder
#  (if macOS refuses: open Terminal, type  bash  and a space, drag this file
#  into the window, press Enter).
#  Staging lives in  ~/Documents/OxyPC-Staging  (created if new).
#  Needs: PostgreSQL and Python 3.11+ (it tells you how if missing).
#  Only STAGING on this Mac is changed. Production is never touched.
# ============================================================================
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$HOME/Documents/OxyPC-Staging"
APP="$ROOT/app"
PORT=5433
step() { echo; echo "==> $1"; }
ok()   { echo "    OK  $1"; }
fail() { echo; echo "FAILED: $1"; echo; read -r -p "Press Enter to close" _; exit 1; }

for need in database.sql code backup_info.txt; do
  [ -e "$HERE/$need" ] || fail "This folder is not an unzipped OxyPC backup ($need missing). Unzip the backup first, then run this file from inside it."
done
info() { grep -E "^$1=" "$HERE/backup_info.txt" | head -1 | cut -d= -f2- | tr -d '\r'; }
COMMIT="$(info commit)"; COMMIT_SHORT="$(info commit_short)"

echo "OxyPC STAGING restore"
echo "  Backup made : $(info made_at)  (code $COMMIT_SHORT)"
echo "  Restore to  : $ROOT"
echo
echo "This REPLACES the staging code, database and uploads on this Mac."
read -r -p "Type YES to continue: " ans
[ "$ans" = "YES" ] || fail "Cancelled. Nothing was changed."

# ---- database settings from the backup's .env ----
URL="$(grep -E '^OXYPC_DATABASE_URL=' "$HERE/code/.env" | head -1 | cut -d= -f2- | tr -d '\r')"
[ -n "$URL" ] || fail "Could not read OXYPC_DATABASE_URL from the backup's .env"
SCHEME="${URL%%://*}"; REST="${URL#*://}"; CREDS="${REST%%@*}"; HOSTPART="${REST#*@}"
DBUSER="${CREDS%%:*}"; DBPASS_RAW="${CREDS#*:}"; [ "$DBPASS_RAW" = "$CREDS" ] && DBPASS_RAW=""
DB="${HOSTPART#*/}"; DB="${DB%%\?*}"
DBPASS="$(python3 -c 'import sys,urllib.parse;print(urllib.parse.unquote(sys.argv[1]))' "$DBPASS_RAW" 2>/dev/null || echo "$DBPASS_RAW")"

mkdir -p "$ROOT"

# ---- 1. stop staging if running ----
step "Stopping staging app if running"
PIDS="$(lsof -ti tcp:8001 2>/dev/null)"; [ -n "$PIDS" ] && kill $PIDS 2>/dev/null; sleep 1
ok "Stopped (or was not running)"

# ---- 2. PostgreSQL ----
step "Staging database server (port $PORT)"
PGBIN=""
for d in "$(dirname "$(command -v pg_ctl 2>/dev/null)" 2>/dev/null)" \
         /opt/homebrew/opt/postgresql@1{8,7,6,5}/bin /usr/local/opt/postgresql@1{8,7,6,5}/bin \
         /opt/homebrew/opt/postgresql/bin /usr/local/opt/postgresql/bin \
         /Applications/Postgres.app/Contents/Versions/latest/bin; do
  [ -n "$d" ] && [ -x "$d/pg_ctl" ] && { PGBIN="$d"; break; }
done
[ -n "$PGBIN" ] || fail "PostgreSQL is not installed. Install it with:  brew install postgresql@17   (or Postgres.app), then run this file again."
PGDATA="$ROOT/pgdata"; SUPERFILE="$ROOT/staging_db_superuser_password.txt"
if [ ! -f "$PGDATA/PG_VERSION" ]; then
  SUPER="$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 24)"
  PWF="$(mktemp)"; printf '%s' "$SUPER" > "$PWF"
  "$PGBIN/initdb" -D "$PGDATA" -U postgres --pwfile="$PWF" -A scram-sha-256 -E UTF8 >/dev/null || { rm -f "$PWF"; fail "initdb failed"; }
  rm -f "$PWF"
  echo "postgres superuser password for STAGING db only (port $PORT): $SUPER" > "$SUPERFILE"
  ok "New staging database folder created at $PGDATA"
fi
if ! "$PGBIN/pg_isready" -h localhost -p $PORT -q; then
  "$PGBIN/pg_ctl" -D "$PGDATA" -l "$ROOT/pgdata.log" -o "-p $PORT -k /tmp" -w start >/dev/null || fail "Staging database would not start. See $ROOT/pgdata.log"
fi
[ -f "$SUPERFILE" ] || fail "staging_db_superuser_password.txt not found in $ROOT"
export PGPASSWORD="$(sed 's/.*: //' "$SUPERFILE" | tr -d '\r\n ')"
PSQL=("$PGBIN/psql" -U postgres -h localhost -p $PORT)
ok "Running on port $PORT"

# ---- 3. code ----
step "Restoring code"
mkdir -p "$APP"
rsync -a --exclude venv --exclude .venv --exclude .git --exclude __pycache__ --exclude uploads "$HERE/code/" "$APP/" || fail "Copying code failed"
NEWURL="$SCHEME://$DBUSER${DBPASS_RAW:+:$DBPASS_RAW}@localhost:$PORT/$DB"
awk -v u="$NEWURL" '{ sub(/\r$/,""); if ($0 ~ /^OXYPC_DATABASE_URL=/) print "OXYPC_DATABASE_URL=" u; else print }' "$APP/.env" > "$APP/.env.tmp" && mv "$APP/.env.tmp" "$APP/.env"
if [ -d "$APP/.git" ] && [ -n "$COMMIT" ] && command -v git >/dev/null; then
  git -C "$APP" cat-file -e "$COMMIT^{commit}" 2>/dev/null || git -C "$APP" fetch -q origin 2>/dev/null
  git -C "$APP" reset -q "$COMMIT" 2>/dev/null
fi
ok "Code $COMMIT_SHORT in $APP"

# ---- 4. python packages ----
step "Python packages"
VPY="$APP/venv/bin/python"
if [ ! -x "$VPY" ]; then
  PY=""
  for c in python3.12 python3.13 python3.11 python3; do
    command -v $c >/dev/null && $c -c 'import sys; sys.exit(0 if sys.version_info>=(3,11) else 1)' && { PY=$c; break; }
  done
  [ -n "$PY" ] || fail "Python 3.11+ is not installed. Install it with:  brew install python@3.12   then run this file again."
  $PY -m venv "$APP/venv" || fail "Could not create the Python environment"
fi
HASH="$(shasum "$APP/requirements.txt" | cut -d' ' -f1)"
if [ "$(cat "$APP/venv/.requirements_hash" 2>/dev/null)" != "$HASH" ]; then
  "$VPY" -m pip install -q --upgrade pip
  "$VPY" -m pip install -q -r "$APP/requirements.txt" || fail "pip install failed - check the internet connection and try again."
  echo "$HASH" > "$APP/venv/.requirements_hash"
fi
ok "Ready"

# ---- 5. database ----
step "Restoring database $DB (a minute or two)"
SQLPASS="${DBPASS//\'/\'\'}"
if [ "$("${PSQL[@]}" -tAc "SELECT 1 FROM pg_roles WHERE rolname='$DBUSER'")" = "1" ]; then
  "${PSQL[@]}" -q -c "ALTER ROLE \"$DBUSER\" LOGIN PASSWORD '$SQLPASS';"
else
  "${PSQL[@]}" -q -c "CREATE ROLE \"$DBUSER\" LOGIN PASSWORD '$SQLPASS';"
fi
"${PSQL[@]}" -q -c "DROP DATABASE IF EXISTS \"$DB\" WITH (FORCE);"
"${PSQL[@]}" -q -c "CREATE DATABASE \"$DB\" OWNER \"$DBUSER\" ENCODING 'UTF8' TEMPLATE template0;" || fail "Could not create the database."
# older psql versions don't know the \restrict lines newer pg_dump writes - drop them
SQL="$(mktemp)"; grep -v -E '^\\(un)?restrict ' "$HERE/database.sql" > "$SQL"
"${PSQL[@]}" -d "$DB" -q -v ON_ERROR_STOP=0 -c "SET ROLE \"$DBUSER\";" -f "$SQL" > "$ROOT/restore_log.txt" 2>&1
rm -f "$SQL"
"${PSQL[@]}" -d "$DB" -q -c "DO \$\$ BEGIN IF to_regclass('public.webhooks') IS NOT NULL THEN UPDATE webhooks SET is_active = false; END IF; END \$\$;"
for t in users lots devices sales; do
  n="$("${PSQL[@]}" -d "$DB" -tAc "SELECT count(*) FROM $t" 2>/dev/null)"; n="${n:-n/a}"
  printf "    %-8s %s\n" "$t" "$n"
done
unset PGPASSWORD
ok "Database restored (details in restore_log.txt; outbound webhooks switched off)"

# ---- 6. uploads ----
step "Restoring uploaded files"
if [ -d "$HERE/uploads" ]; then rsync -a "$HERE/uploads/" "$APP/uploads/"; ok "Copied"; else ok "None in this backup"; fi

# ---- 7. start script + start ----
cat > "$ROOT/START_STAGING.command" <<EOS
#!/bin/bash
# Starts OxyPC STAGING on this Mac: database (port $PORT) + app on http://localhost:8001
"$PGBIN/pg_isready" -h localhost -p $PORT -q || "$PGBIN/pg_ctl" -D "$PGDATA" -l "$ROOT/pgdata.log" -o "-p $PORT -k /tmp" -w start
cd "$APP" && exec "$VPY" -m uvicorn main:app --host 0.0.0.0 --port 8001 --reload --reload-exclude venv --reload-exclude uploads
EOS
chmod +x "$ROOT/START_STAGING.command"
echo
echo "DONE. Starting staging - open http://localhost:8001 (keep this window open)."
echo "Next time, start it with ~/Documents/OxyPC-Staging/START_STAGING.command"
echo "Sign in with the same username/password as on the machine the backup came from."
cd "$APP" && exec "$VPY" -m uvicorn main:app --host 0.0.0.0 --port 8001 --reload --reload-exclude venv --reload-exclude uploads
