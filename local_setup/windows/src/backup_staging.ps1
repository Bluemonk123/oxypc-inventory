param([string]$Root)
# ============================================================================
#  OxyPC STAGING - ONE-CLICK FULL BACKUP (2026-10-17)
#  Makes ONE zip:  OxyPC-Staging-Backups\OxyPC_Staging_Backup_YYYY-MM-DD_HHMM.zip
#  containing
#     database.sql            full staging database
#     uploads\                files uploaded in the app
#     code\                   app code incl. .env (no venv / .git / caches)
#     RESTORE_ON_WINDOWS.bat  double-click on any Windows PC to restore all of it
#     RESTORE_ON_MAC.command  double-click on any Mac to restore all of it
#     UPDATE_CODE_FROM_GITHUB.command  Mac: later, pull the latest code from GitHub
#     LOAD_PRODUCTION_BACKUP.command   Mac: load a production oxypc_*.sql.gz into staging
#     staging_scripts\        OxyPC_Staging.bat + backup_kit, for a brand-new PC
#     backup_info.txt, README_RESTORE.txt
#  Old backups are kept - delete old zips yourself when no longer needed.
# ============================================================================
$ErrorActionPreference = "Continue"
if (-not $Root) { $Root = $env:OXYPC_STAGING_ROOT }
$Root = $Root.TrimEnd("\")
function Fail($m) { Write-Host ""; Write-Host "FAILED: $m" -ForegroundColor Red; exit 1 }
$Kit = Join-Path $Root "backup_kit"
if (-not (Test-Path $Kit)) { $Kit = Join-Path $Root "app\local_setup\backup_kit" }   # kit shipped with the code
foreach ($f in @("RESTORE_ON_WINDOWS.bat", "RESTORE_ON_MAC.command", "make_zip.py", "README_RESTORE.txt")) {
  if (-not (Test-Path (Join-Path $Kit $f))) { Fail "backup_kit\$f is missing - it is needed to build the backup." }
}

# PostgreSQL bin folder + port, as written by SETUP_STAGING
$cfg = @{}
Get-Content (Join-Path $Root "staging_paths.bat") | ForEach-Object { if ($_ -match '^set "(\w+)=(.*)"$') { $cfg[$Matches[1]] = $Matches[2] } }
$PgDump = Join-Path $cfg["PGBIN"] "pg_dump.exe"

# Database name / user / password from app\.env (OXYPC_DATABASE_URL)
$envLine = (Get-Content (Join-Path $Root "app\.env") | Where-Object { $_ -match '^OXYPC_DATABASE_URL=' }) -replace '^OXYPC_DATABASE_URL=',''
if ($envLine -notmatch '^[^:]+://(?<user>[^:@/]+)(:(?<pass>[^@]*))?@(?<host>[^:/]+):(?<port>\d+)/(?<db>[^?]+)') { Fail "Could not read OXYPC_DATABASE_URL from app\.env" }
$User=$Matches.user; $Pass=$Matches.pass; $DbHost=$Matches.host; $Port=$Matches.port; $Db=$Matches.db
if ($Port -ne "5433" -and $Db -notmatch 'staging') { Fail "app\.env does not point at the staging database ($Db on port $Port) - refusing to back up." }

# Make sure the staging database is running
& (Join-Path $PSScriptRoot "ensure_db.ps1") | Out-Host
if ($LASTEXITCODE -ne 0) { Fail "Staging database is not running." }

$Stamp   = Get-Date -Format "yyyy-MM-dd_HHmm"
$Backups = Join-Path $Root "OxyPC-Staging-Backups"
$Work    = Join-Path $Backups "_building_$Stamp"
$Zip     = Join-Path $Backups "OxyPC_Staging_Backup_$Stamp.zip"
New-Item -ItemType Directory -Force -Path $Work | Out-Null

try {
  # 1. Database (plain SQL: restores on any PostgreSQL version, Windows or Mac)
  Write-Host "1/4  Exporting database $Db ..."
  if ($Pass) { $env:PGPASSWORD = [Uri]::UnescapeDataString($Pass) }
  & $PgDump -h $DbHost -p $Port -U $User -d $Db --no-owner --no-acl -Fp -f (Join-Path $Work "database.sql")
  $dumpOk = ($LASTEXITCODE -eq 0); $env:PGPASSWORD = $null
  if (-not $dumpOk) { Fail "pg_dump failed" }

  # 2. Uploaded files
  $Uploads = Join-Path $Root "app\uploads"
  if (Test-Path $Uploads) {
    Write-Host "2/4  Copying uploaded files ..."
    robocopy $Uploads (Join-Path $Work "uploads") /E /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { Fail "Copying uploads failed (robocopy code $LASTEXITCODE)" }
  } else { Write-Host "2/4  No uploads folder - skipped" }

  # 3. Code (without venv / .git / caches / uploads - uploads are in step 2)
  Write-Host "3/4  Copying code ..."
  robocopy (Join-Path $Root "app") (Join-Path $Work "code") /E /NFL /NDL /NJH /NJS /NP `
    /XD venv .venv .git __pycache__ node_modules uploads .pytest_cache /XF *.pyc | Out-Null
  if ($LASTEXITCODE -ge 8) { Fail "Copying code failed (robocopy code $LASTEXITCODE)" }

  # 4. Restore files + staging scripts + info
  Write-Host "4/4  Adding restore files ..."
  Copy-Item (Join-Path $Kit "RESTORE_ON_WINDOWS.bat") $Work
  Copy-Item (Join-Path $Kit "RESTORE_ON_MAC.command") $Work
  foreach ($m in @("UPDATE_CODE_FROM_GITHUB.command", "LOAD_PRODUCTION_BACKUP.command")) { $mp = Join-Path $Kit $m; if (Test-Path $mp) { Copy-Item $mp $Work } }
  Copy-Item (Join-Path $Kit "README_RESTORE.txt") $Work
  $Scripts = Join-Path $Work "staging_scripts"
  New-Item -ItemType Directory -Force -Path (Join-Path $Scripts "backup_kit") | Out-Null
  foreach ($f in @("OxyPC_Staging.bat", "OxyPC_Staging.command")) {
    $p = Join-Path $Root $f; if (Test-Path $p) { Copy-Item $p $Scripts }
  }
  Copy-Item (Join-Path $Kit "*") (Join-Path $Scripts "backup_kit")

  $commit = ""; $short = ""; $subject = ""
  try {
    $commit  = (& git -C (Join-Path $Root "app") rev-parse HEAD 2>$null)
    $short   = (& git -C (Join-Path $Root "app") rev-parse --short HEAD 2>$null)
    $subject = (& git -C (Join-Path $Root "app") log -1 --format="%s" 2>$null)
  } catch { }
  @(
    "made_at=$(Get-Date -Format 'yyyy-MM-dd HH:mm')",
    "made_on=$env:COMPUTERNAME",
    "database=$Db",
    "commit=$commit",
    "commit_short=$short",
    "commit_subject=$subject"
  ) | Set-Content (Join-Path $Work "backup_info.txt")

  # Zip with Python so the Mac restore file keeps its 'executable' flag
  $Py = Join-Path $Root "app\venv\Scripts\python.exe"
  if (-not (Test-Path $Py)) { Fail "app\venv\Scripts\python.exe not found (needed to build the zip)." }
  Write-Host "Zipping ..."
  & $Py (Join-Path $Kit "make_zip.py") $Work $Zip
  if ($LASTEXITCODE -ne 0) { Fail "Building the zip failed." }
}
finally {
  # remove only this run's temporary build folder
  if (Test-Path $Work) { Remove-Item -LiteralPath $Work -Recurse -Force }
}

$size = "{0:N1} MB" -f ((Get-Item $Zip).Length / 1MB)
Write-Host ""
Write-Host "DONE - $Zip ($size)" -ForegroundColor Green
Write-Host "To restore on another PC/Mac: copy this ONE zip there, unzip it, and double-click"
Write-Host "RESTORE_ON_WINDOWS.bat (Windows) or RESTORE_ON_MAC.command (Mac)."
