<#
  Makes sure the STAGING PostgreSQL (port 5433) is running and accepting connections.
  Started as a hidden background process so closing any console window does not stop it.
  Called by OxyPC_Staging.bat. Exit code 0 = ready, 1 = failed.
#>
$ErrorActionPreference = "Continue"
$Root = $env:OXYPC_STAGING_ROOT.TrimEnd("\")
$cfg = @{}
Get-Content (Join-Path $Root "staging_paths.bat") | ForEach-Object { if ($_ -match '^set "(\w+)=(.*)"$') { $cfg[$Matches[1]] = $Matches[2] } }
$PgBin = $cfg["PGBIN"]; $PgData = $cfg["PGDATA_DIR"]; $Port = $cfg["PGPORT_STAGING"]
$IsReady = Join-Path $PgBin "pg_isready.exe"
$PgCtl   = Join-Path $PgBin "pg_ctl.exe"
$Log     = Join-Path $Root "pgdata.log"

function Ready { & $IsReady -h localhost -p $Port -q; return ($LASTEXITCODE -eq 0) }

if (Ready) { Write-Host "Staging database already running (port $Port)."; exit 0 }

Write-Host "Starting staging database on port $Port ..."
# A window that was closed can leave a stale lock file behind; pg_ctl handles it,
# but only if no live postgres owns it - which is true here since Ready failed.
Start-Process -FilePath $PgCtl -WindowStyle Hidden -ArgumentList @(
    "start", "-D", "`"$PgData`"", "-l", "`"$Log`"", "-o", "`"-p $Port`""
)
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 1
    if (Ready) { Write-Host "Staging database is ready."; exit 0 }
}
Write-Host "Staging database did not start within 30 seconds. See pgdata.log" -ForegroundColor Red
exit 1
