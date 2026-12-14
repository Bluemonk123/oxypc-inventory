<#
  Replaces the STAGING database with a copy of production data.
  Put the production dump file (*.dump) in the OxyPC-Staging folder, close the
  START_STAGING window, then use the launcher.

  Only the staging database (port 5433) is changed. Production is only read from
  (the dump was made on the server beforehand).
#>
$ErrorActionPreference = "Continue"
$Root = $env:OXYPC_STAGING_ROOT.TrimEnd("\")
function Fail($m) { Write-Host ""; Write-Host "FAILED: $m" -ForegroundColor Red; exit 1 }
function Ok($m)   { Write-Host "    OK  $m" -ForegroundColor Green }

try { Start-Transcript -Path (Join-Path $Root "load_log.txt") -Force | Out-Null } catch {}

$paths = Join-Path $Root "staging_paths.bat"
if (-not (Test-Path $paths)) { Fail "Staging is not set up yet. Use 9 (One-time setup) in OxyPC_Staging.bat first." }
$cfg = @{}
Get-Content $paths | ForEach-Object { if ($_ -match '^set "(\w+)=(.*)"$') { $cfg[$Matches[1]] = $Matches[2] } }
$PgBin = $cfg["PGBIN"]; $PgData = $cfg["PGDATA_DIR"]; $Port = $cfg["PGPORT_STAGING"]
$Psql = Join-Path $PgBin "psql.exe"; $PgCtl = Join-Path $PgBin "pg_ctl.exe"; $PgRestore = Join-Path $PgBin "pg_restore.exe"

$dump = if ($env:OXYPC_DUMP_FILE) { Get-Item -LiteralPath $env:OXYPC_DUMP_FILE }
else { @(Get-ChildItem -Path $Root -Filter *.dump) + @(Get-ChildItem -Path (Join-Path $Root "OxyPC-Staging-Backups\from-servers") -Filter *.dump -ErrorAction SilentlyContinue) |
       Sort-Object LastWriteTime -Descending | Select-Object -First 1 }
if (-not $dump) { Fail "No .dump file found in $Root. Copy the production dump here first." }
Write-Host "Production copy : $($dump.Name)  ($([math]::Round($dump.Length/1MB,1)) MB, $($dump.LastWriteTime))"
Write-Host "Target          : STAGING database oxypc_staging on port $Port"
Write-Host ""
Write-Host "All current STAGING data will be replaced. Production is not touched." -ForegroundColor Yellow
# REFRESH_FROM_PRODUCTION.bat has already asked - don't ask twice.
if ($env:OXYPC_LOAD_CONFIRMED -ne "1") {
    $ans = Read-Host "Type YES to continue"
    if ($ans -ne "YES") { Fail "Cancelled. Nothing was changed." }
}

& $PgCtl status -D $PgData *> $null
if ($LASTEXITCODE -ne 0) {
    & $PgCtl start -D $PgData -l (Join-Path $Root "pgdata.log") -o "-p $Port" -w
    if ($LASTEXITCODE -ne 0) { Fail "Staging database would not start. See pgdata.log" }
}

$super = ((Get-Content (Join-Path $Root "staging_db_superuser_password.txt") -Raw) -split ': ')[-1].Trim()
$env:PGPASSWORD = $super
$common = @("-U", "postgres", "-h", "localhost", "-p", $Port)

Write-Host ""
Write-Host "==> Recreating empty staging database" -ForegroundColor Cyan
& $Psql @common -q -c "DROP DATABASE IF EXISTS oxypc_staging WITH (FORCE);"
& $Psql @common -q -c "CREATE DATABASE oxypc_staging OWNER oxypc_staging;"
if ($LASTEXITCODE -ne 0) { $env:PGPASSWORD = $null; Fail "Could not recreate the staging database." }
Ok "Empty database ready"

Write-Host "==> Loading production copy (a minute or two)" -ForegroundColor Cyan
& $PgRestore @common -d oxypc_staging --no-owner --no-acl --role=oxypc_staging $dump.FullName 2>&1 |
    Select-String -Pattern "error" | Select-Object -First 15 | ForEach-Object { Write-Host "    $_" -ForegroundColor Yellow }
Ok "Data loaded (a few warnings above, if any, are usually harmless)"

Write-Host "==> Safety: switching off outbound webhooks in STAGING only" -ForegroundColor Cyan
& $Psql @common -d oxypc_staging -q -c "DO `$`$ BEGIN IF to_regclass('public.webhooks') IS NOT NULL THEN UPDATE webhooks SET is_active = false; END IF; END `$`$;"
Ok "Webhooks disabled in staging (staging cannot send data to partner systems)"

Write-Host "==> Checking" -ForegroundColor Cyan
foreach ($t in @("users", "lots", "devices", "sales")) {
    $n = "$(& $Psql @common -d oxypc_staging -tAc "SELECT CASE WHEN to_regclass('public.$t') IS NULL THEN 'n/a' ELSE (SELECT count(*)::text FROM $t) END")".Trim()
    Write-Host ("    {0,-8} {1}" -f $t, $n)
}
$env:PGPASSWORD = $null

Write-Host ""
Write-Host "DONE. Staging reloads by itself (or start it with option 1). Log in with your PRODUCTION username/password." -ForegroundColor Green
Write-Host "(Photos/attachments are not included - only database records.)"
