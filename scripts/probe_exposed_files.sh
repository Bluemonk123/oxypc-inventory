#!/bin/bash
# Exposed-files probe (Data Security Checklist E11, 2026-12-05).
#   bash scripts/probe_exposed_files.sh https://app.oxypc.com
# Every path must answer 404 (or 401/403); TRACE must be refused. Read-only GETs.
set -u
BASE=${1:?usage: probe_exposed_files.sh https://host}
fail=0
for p in /.git/HEAD /.git/config /.env /config.ini /docker-compose.yml /Dockerfile /requirements.txt \
         /backups/ /backup.sql /oxypc_db.sql /dump.sql /errors.log /server_log.txt /uploads/ /static/ \
         /docs /redoc /openapi.json /server-status /nginx_status /.DS_Store /alembic.ini /main.py \
         /.github/workflows/deploy.yml /deploy/DEPLOY.md; do
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 "$BASE$p")
  case "$code" in 404|401|403|302|303) printf 'ok    %s %s\n' "$code" "$p" ;; *) printf 'OPEN  %s %s\n' "$code" "$p"; fail=1 ;; esac
done
code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 -X TRACE "$BASE/")
case "$code" in 405|403|501|400) echo "ok    $code TRACE" ;; *) echo "OPEN  $code TRACE"; fail=1 ;; esac
[ $fail = 0 ] && echo "PASS — nothing exposed" || echo "FAIL — fix the OPEN lines"
exit $fail
