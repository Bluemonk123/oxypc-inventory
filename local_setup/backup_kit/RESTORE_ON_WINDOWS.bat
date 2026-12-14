<# : ---- Windows batch part (PowerShell sees this as a comment) ----
@echo off
title OxyPC STAGING - restore from this backup
set "RESTORE_HERE=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "iex ((Get-Content -LiteralPath '%~f0' -Raw))"
echo.
pause
exit /b
#>
# ============================================================================
#  OxyPC STAGING - restore code + database + uploads from THIS backup folder
#  Double-click RESTORE_ON_WINDOWS.bat inside the unzipped backup folder.
#  Staging lives in  %USERPROFILE%\Documents\OxyPC-Staging  (created if new).
#  Needs: PostgreSQL and Python 3.11+ installed (it tells you how if missing).
#  Only STAGING on this PC is changed. Production is never touched.
# ============================================================================
# "Continue": psql/git write notices to stderr, which Windows PowerShell would
# otherwise treat as fatal when redirected. Every step checks its own result.
$ErrorActionPreference = "Continue"
$Here = $env:RESTORE_HERE.TrimEnd("\")
$Root = Join-Path $env:USERPROFILE "Documents\OxyPC-Staging"
$App  = Join-Path $Root "app"
$Port = "5433"
function Step($m) { Write-Host ""; Write-Host "==> $m" -ForegroundColor Cyan }
function Ok($m)   { Write-Host "    OK  $m" -ForegroundColor Green }
function Fail($m) { Write-Host ""; Write-Host "FAILED: $m" -ForegroundColor Red; exit 1 }

foreach ($need in @("database.sql", "code", "backup_info.txt")) {
  if (-not (Test-Path (Join-Path $Here $need))) { Fail "This folder is not an unzipped OxyPC backup ($need missing). Unzip the backup first, then run this file from inside it." }
}
$info = @{}
Get-Content (Join-Path $Here "backup_info.txt") | ForEach-Object { if ($_ -match '^(\w+)=(.*)$') { $info[$Matches[1]] = $Matches[2] } }

Write-Host "OxyPC STAGING restore" -ForegroundColor White
Write-Host "  Backup made : $($info['made_at'])  (code $($info['commit_short']))"
Write-Host "  Restore to  : $Root"
Write-Host ""
Write-Host "This REPLACES the staging code, database and uploads on this PC." -ForegroundColor Yellow
if ((Read-Host "Type YES to continue") -ne "YES") { Fail "Cancelled. Nothing was changed." }

# ---- Database settings from the backup's .env (same user/password/db name) ----
$envFile = Join-Path $Here "code\.env"
if (-not (Test-Path $envFile)) { Fail "code\.env missing from the backup." }
$url = ((Get-Content $envFile | Where-Object { $_ -match '^OXYPC_DATABASE_URL=' }) -replace '^OXYPC_DATABASE_URL=','').Trim()
if ($url -notmatch '^(?<scheme>[^:]+)://(?<user>[^:@/]+)(:(?<pass>[^@]*))?@[^/]+/(?<db>[^?]+)') { Fail "Could not read OXYPC_DATABASE_URL from the backup's .env" }
$Scheme=$Matches.scheme; $DbUser=$Matches.user; $DbPassRaw=$Matches.pass; $Db=$Matches.db
$DbPass = [Uri]::UnescapeDataString($DbPassRaw)

New-Item -ItemType Directory -Force -Path $Root | Out-Null

# ---- 1. Stop staging if it is running (it holds files and DB connections) ----
Step "Stopping staging app if running"
Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -match 'uvicorn' -and $_.CommandLine -match '8001' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 1
Ok "Stopped (or was not running)"

# ---- 2. PostgreSQL: use the existing staging cluster, or create one ----
Step "Staging database server (port $Port)"
$paths = Join-Path $Root "staging_paths.bat"
$superFile = Join-Path $Root "staging_db_superuser_password.txt"
if (Test-Path $paths) {
  $cfg = @{}; Get-Content $paths | ForEach-Object { if ($_ -match '^set "(\w+)=(.*)"$') { $cfg[$Matches[1]] = $Matches[2] } }
  $PgBin = $cfg["PGBIN"]; $PgData = $cfg["PGDATA_DIR"]; $Port = $cfg["PGPORT_STAGING"]
} else {
  $pgctl = Get-ChildItem "C:\Program Files\PostgreSQL\*\bin\pg_ctl.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -First 1
  if (-not $pgctl) { Fail "PostgreSQL is not installed. Install it (e.g. 'winget install PostgreSQL.PostgreSQL.17' in a terminal), then run this file again." }
  $PgBin = $pgctl.DirectoryName; $PgData = Join-Path $Root "pgdata"
  if (-not (Test-Path (Join-Path $PgData "PG_VERSION"))) {
    $super = -join ((48..57) + (65..90) + (97..122) | Get-Random -Count 24 | ForEach-Object { [char]$_ })
    $pw = Join-Path $env:TEMP "oxypc_pw.txt"; Set-Content -Path $pw -Value $super -NoNewline
    & (Join-Path $PgBin "initdb.exe") -D $PgData -U postgres --pwfile=$pw -A scram-sha-256 -E UTF8 | Out-Null
    Remove-Item $pw -Force
    if ($LASTEXITCODE -ne 0) { Fail "initdb failed - could not create the staging database folder." }
    Set-Content -Path $superFile -Value "postgres superuser password for STAGING db only (port $Port): $super"
    Ok "New staging database folder created at $PgData"
  }
  @("set `"PGBIN=$PgBin`"", "set `"PGDATA_DIR=$PgData`"", "set `"PGPORT_STAGING=$Port`"") | Set-Content $paths
}
$Psql = Join-Path $PgBin "psql.exe"; $PgCtl = Join-Path $PgBin "pg_ctl.exe"; $IsReady = Join-Path $PgBin "pg_isready.exe"
& $IsReady -h localhost -p $Port -q
if ($LASTEXITCODE -ne 0) {
  Start-Process -FilePath $PgCtl -WindowStyle Hidden -ArgumentList @("start","-D","`"$PgData`"","-l","`"$(Join-Path $Root 'pgdata.log')`"","-o","`"-p $Port`"")
  for ($i = 0; $i -lt 30; $i++) { Start-Sleep 1; & $IsReady -h localhost -p $Port -q; if ($LASTEXITCODE -eq 0) { break } }
  if ($LASTEXITCODE -ne 0) { Fail "Staging database would not start. See $Root\pgdata.log" }
}
if (-not (Test-Path $superFile)) { Fail "staging_db_superuser_password.txt not found in $Root" }
$env:PGPASSWORD = ((Get-Content $superFile -Raw) -split ': ')[-1].Trim()
$su = @("-U","postgres","-h","localhost","-p",$Port)
Ok "Running on port $Port"

# ---- 3. Code ----
Step "Restoring code"
New-Item -ItemType Directory -Force -Path $App | Out-Null
robocopy (Join-Path $Here "code") $App /E /NFL /NDL /NJH /NJS /NP /XD venv .venv .git __pycache__ uploads | Out-Null
if ($LASTEXITCODE -ge 8) { Fail "Copying code failed (robocopy $LASTEXITCODE)" }
# point .env at THIS machine's staging database
$newUrl = "$Scheme`://$DbUser`:$DbPassRaw@localhost:$Port/$Db"
(Get-Content (Join-Path $App ".env")) | ForEach-Object { if ($_ -match '^OXYPC_DATABASE_URL=') { "OXYPC_DATABASE_URL=$newUrl" } else { $_ } } | Set-Content (Join-Path $App ".env")
# keep git (if present) in step with the restored code so RUN_STAGING can update later
if ((Test-Path (Join-Path $App ".git")) -and $info['commit'] -and (Get-Command git -ErrorAction SilentlyContinue)) {
  git -C $App cat-file -e "$($info['commit'])^{commit}" 2>$null
  if ($LASTEXITCODE -ne 0) { git -C $App fetch -q origin 2>$null }
  git -C $App reset -q $info['commit'] 2>$null
}
Ok "Code $($info['commit_short']) in $App"

# ---- 4. Python packages ----
Step "Python packages"
$VPy = Join-Path $App "venv\Scripts\python.exe"
if (-not (Test-Path $VPy)) {
  $py = $null
  foreach ($c in @(@("py","-3.12"), @("py","-3.13"), @("py","-3.11"), @("python"))) {
    try { & $c[0] $c[1..9] -c "import sys; sys.exit(0 if sys.version_info>=(3,11) else 1)" 2>$null; if ($LASTEXITCODE -eq 0) { $py = $c; break } } catch {}
  }
  if (-not $py) { Fail "Python 3.11+ is not installed. Install it (e.g. 'winget install Python.Python.3.12'), then run this file again." }
  & $py[0] $py[1..9] -m venv (Join-Path $App "venv")
}
$req = Join-Path $App "requirements.txt"; $stamp = Join-Path $App "venv\.requirements_hash"
$hash = (Get-FileHash $req).Hash
if (-not (Test-Path $stamp) -or (Get-Content $stamp) -ne $hash) {
  & $VPy -m pip install -q --upgrade pip
  & $VPy -m pip install -q -r $req
  if ($LASTEXITCODE -ne 0) { Fail "pip install failed - check the internet connection and try again." }
  Set-Content $stamp $hash
}
Ok "Ready"

# ---- 5. Database ----
Step "Restoring database $Db (a minute or two)"
$exists = (& $Psql @su -tAc "SELECT 1 FROM pg_roles WHERE rolname='$DbUser'")
$sqlPass = $DbPass.Replace("'", "''")
if ("$exists".Trim() -ne "1") { & $Psql @su -q -c "CREATE ROLE $DbUser LOGIN PASSWORD '$sqlPass';" }
else { & $Psql @su -q -c "ALTER ROLE $DbUser LOGIN PASSWORD '$sqlPass';" }
& $Psql @su -q -c "DROP DATABASE IF EXISTS $Db WITH (FORCE);"
& $Psql @su -q -c "CREATE DATABASE $Db OWNER $DbUser ENCODING 'UTF8' TEMPLATE template0;"
if ($LASTEXITCODE -ne 0) { Fail "Could not create the database." }
$log = Join-Path $Root "restore_log.txt"
& $Psql @su -d $Db -q -v ON_ERROR_STOP=0 -c "SET ROLE $DbUser;" -f (Join-Path $Here "database.sql") *> $log
& $Psql @su -d $Db -q -c "DO `$`$ BEGIN IF to_regclass('public.webhooks') IS NOT NULL THEN UPDATE webhooks SET is_active = false; END IF; END `$`$;"
foreach ($t in @("users","lots","devices","sales")) {
  $n = "$(& $Psql @su -d $Db -tAc "SELECT count(*) FROM $t" 2>$null)".Trim(); if (-not $n) { $n = "n/a" }
  Write-Host ("    {0,-8} {1}" -f $t, $n)
}
$env:PGPASSWORD = $null
Ok "Database restored (details in restore_log.txt; outbound webhooks switched off)"

# ---- 6. Uploaded files ----
Step "Restoring uploaded files"
if (Test-Path (Join-Path $Here "uploads")) {
  robocopy (Join-Path $Here "uploads") (Join-Path $App "uploads") /E /NFL /NDL /NJH /NJS /NP | Out-Null
  Ok "Copied"
} else { Ok "None in this backup" }

# ---- 7. Staging scripts (fresh PC) + start ----
# fresh PC: add the staging scripts (START/STOP/RUN/BACKUP...) - never overwrites existing ones
if (Test-Path (Join-Path $Here "staging_scripts")) {
  robocopy (Join-Path $Here "staging_scripts") $Root /E /XC /XN /XO /NFL /NDL /NJH /NJS /NP | Out-Null
}
Step "Starting staging"
$start = Join-Path $Root "START_STAGING.bat"
if (Test-Path $start) {
  Start-Process -FilePath $start -WorkingDirectory $Root
  Write-Host ""
  Write-Host "DONE. Staging is starting in a new window - open http://localhost:8001" -ForegroundColor Green
} else {
  Write-Host ""
  Write-Host "DONE. Start staging with:  $VPy -m uvicorn main:app --port 8001  (run inside $App)" -ForegroundColor Green
}
Write-Host "Sign in with the same username/password as on the machine the backup came from."
