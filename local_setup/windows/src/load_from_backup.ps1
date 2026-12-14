<#
  Loads a production BACKUP file (oxypc_YYYYMMDD_HHMMSS.sql.gz, downloaded from
  production's Admin > Users > Backups) into the STAGING database.
  Use this when option 2 can't reach the server over ssh.
  Looks for the newest oxypc_*.sql.gz in this folder, then in Downloads.
  Only the staging database (oxypc_staging) is replaced. Production is not touched.
#>
$ErrorActionPreference = "Continue"
$Root = $env:OXYPC_STAGING_ROOT.TrimEnd("\")
function Fail($m) { Write-Host ""; Write-Host "FAILED: $m" -ForegroundColor Red; exit 1 }
function Ok($m)   { Write-Host "    OK  $m" -ForegroundColor Green }

try { Start-Transcript -Path (Join-Path $Root "load_backup_log.txt") -Force | Out-Null } catch {}

$paths = Join-Path $Root "staging_paths.bat"
if (-not (Test-Path $paths)) { Fail "Staging is not set up yet. Use 9 (One-time setup) in OxyPC_Staging.bat first." }
$cfg = @{}
Get-Content $paths | ForEach-Object { if ($_ -match '^set "(\w+)=(.*)"$') { $cfg[$Matches[1]] = $Matches[2] } }
$PgBin = $cfg["PGBIN"]; $PgData = $cfg["PGDATA_DIR"]; $Port = $cfg["PGPORT_STAGING"]
$Psql = Join-Path $PgBin "psql.exe"; $PgCtl = Join-Path $PgBin "pg_ctl.exe"

$dl = Join-Path $env:USERPROFILE "Downloads"
$gz = @(Get-ChildItem -Path $Root -Filter "oxypc_*.sql.gz" -ErrorAction SilentlyContinue) +
      @(Get-ChildItem -Path $dl -Filter "oxypc_*.sql.gz" -ErrorAction SilentlyContinue) |
      Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not $gz) { Fail "No oxypc_*.sql.gz backup found in $Root or $dl. Download one from production first." }
Write-Host "Production backup : $($gz.Name)  ($([math]::Round($gz.Length/1MB,1)) MB)  from $($gz.DirectoryName)"
Write-Host "Target            : STAGING database oxypc_staging on port $Port"
Write-Host ""
Write-Host "All current STAGING data will be replaced. Production is not touched." -ForegroundColor Yellow
$ans = Read-Host "Type YES to continue"
if ($ans -ne "YES") { Fail "Cancelled. Nothing was changed." }

Write-Host "==> Unpacking the backup" -ForegroundColor Cyan
$sql = Join-Path $env:TEMP ("oxypc_restore_{0}.sql" -f (Get-Date -Format "yyyyMMddHHmmss"))
try {
    $in = [System.IO.File]::OpenRead($gz.FullName)
    $z = New-Object System.IO.Compression.GZipStream($in, [System.IO.Compression.CompressionMode]::Decompress)
    $out = [System.IO.File]::Create($sql)
    $z.CopyTo($out)
    $out.Close(); $z.Close(); $in.Close()
} catch { Fail "Could not unpack $($gz.Name): $_" }
if ((Get-Item $sql).Length -lt 1MB) { Remove-Item $sql -ErrorAction SilentlyContinue; Fail "The backup looks incomplete (under 1 MB unpacked)." }
Ok ("Unpacked ({0} MB)" -f [math]::Round((Get-Item $sql).Length/1MB,1))

& $PgCtl status -D $PgData *> $null
if ($LASTEXITCODE -ne 0) {
    & $PgCtl start -D $PgData -l (Join-Path $Root "pgdata.log") -o "-p $Port" -w
    if ($LASTEXITCODE -ne 0) { Remove-Item $sql -ErrorAction SilentlyContinue; Fail "Staging database would not start. See pgdata.log" }
}

$super = ((Get-Content (Join-Path $Root "staging_db_superuser_password.txt") -Raw) -split ': ')[-1].Trim()
$env:PGPASSWORD = $super
$common = @("-U", "postgres", "-h", "localhost", "-p", $Port)

Write-Host "==> Recreating empty staging database" -ForegroundColor Cyan
& $Psql @common -q -c "DROP DATABASE IF EXISTS oxypc_staging WITH (FORCE);"
& $Psql @common -q -c "CREATE DATABASE oxypc_staging OWNER oxypc_staging;"
if ($LASTEXITCODE -ne 0) { $env:PGPASSWORD = $null; Remove-Item $sql -ErrorAction SilentlyContinue; Fail "Could not recreate the staging database." }
Ok "Empty database ready"

Write-Host "==> Loading the backup (a few minutes)" -ForegroundColor Cyan
# SET ROLE first: every table is created owned by the staging app's own user.
# The backup's "OWNER TO <production user>" lines then fail harmlessly.
# psql's messages go to a file first and are read AFTER it finishes: piping
# them into "Select-Object -First" stopped psql part-way through the load.
$errFile = Join-Path $env:TEMP "oxypc_restore_errors.txt"
& $Psql @common -d oxypc_staging -q -c "SET ROLE oxypc_staging;" -f $sql 2> $errFile > $null
Remove-Item $sql -ErrorAction SilentlyContinue
Get-Content $errFile -ErrorAction SilentlyContinue | Select-String -Pattern "ERROR" |
    Where-Object { $_ -notmatch "role .* does not exist" -and $_ -notmatch "must be able to SET ROLE" -and $_ -notmatch "must be owner of" } |
    Select-Object -First 15 | ForEach-Object { Write-Host "    $_" -ForegroundColor Yellow }
Ok "Data loaded (a few warnings above, if any, are usually harmless)"

Write-Host "==> Safety: switching off outbound webhooks in STAGING only" -ForegroundColor Cyan
& $Psql @common -d oxypc_staging -q -c "DO `$`$ BEGIN IF to_regclass('public.webhooks') IS NOT NULL THEN UPDATE webhooks SET is_active = false; END IF; END `$`$;"
Ok "Webhooks disabled in staging"

Write-Host "==> Updating table statistics (fast page loads)" -ForegroundColor Cyan
& $Psql @common -d oxypc_staging -q -c "ANALYZE;"
Ok "Statistics updated"

Write-Host "==> Checking" -ForegroundColor Cyan
foreach ($t in @("users", "lots", "devices", "sales", "work_orders")) {
    $n = "$(& $Psql @common -d oxypc_staging -tAc "SELECT CASE WHEN to_regclass('public.$t') IS NULL THEN 'n/a' ELSE (SELECT count(*)::text FROM $t) END")".Trim()
    Write-Host ("    {0,-12} {1}" -f $t, $n)
}
$env:PGPASSWORD = $null

$running = (netstat -ano | Select-String ":8001 .*LISTENING") -ne $null
if ($running) {
    (Get-Item (Join-Path $Root "app\main.py")).LastWriteTime = Get-Date
    Ok "Staging app reloaded - open http://localhost:8001 (Ctrl+F5)"
} else {
    Start-Process -FilePath $env:OXY_SELF -ArgumentList "serve" -WorkingDirectory $Root
    Ok "Staging started in a new window - open http://localhost:8001"
}
Write-Host ""
Write-Host "DONE. Staging now has production data from $($gz.Name)." -ForegroundColor Green
Write-Host "Sign in with your PRODUCTION username and password."
try { Stop-Transcript | Out-Null } catch {}
