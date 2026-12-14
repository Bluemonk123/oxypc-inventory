<#
  One-time: a brand-new staging on this PC straight from GitHub (no backup zip).
    1. downloads the code into app\  (GitHub may ask you to sign in once)
    2. creates the Python environment and installs the packages
    3. creates a private staging database (port 5433) with random passwords
    4. writes app\.env for this PC (never overwrites an existing one)
    5. creates the tables and asks YOU for the first admin login
  Afterwards: option 1 starts it; option 2 copies production data in.
  Nothing outside this staging folder is changed.
#>
$ErrorActionPreference = "Continue"
$Root = $env:OXYPC_STAGING_ROOT.TrimEnd("\")
$App  = Join-Path $Root "app"
$Port = "5433"
$Repo = "https://github.com/Bluemonk123/oxypc-inventory.git"
function Step($m) { Write-Host ""; Write-Host "==> $m" -ForegroundColor Cyan }
function Ok($m)   { Write-Host "    OK  $m" -ForegroundColor Green }
function Fail($m) { Write-Host ""; Write-Host "STOPPED: $m" -ForegroundColor Red; exit 1 }
function NewSecret([int]$n) { -join ((48..57) + (65..90) + (97..122) | Get-Random -Count $n | ForEach-Object { [char]$_ }) }
function NewHex([int]$bytes) { $b = New-Object byte[] $bytes; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); -join ($b | ForEach-Object { $_.ToString("x2") }) }

Write-Host ""
Write-Host "  Fresh staging install from GitHub" -ForegroundColor Yellow
Write-Host "  Folder : $Root"
Write-Host "  Result : empty database + your own admin login. Use option 2 later for production data."
if ((Read-Host "  Type YES to continue") -ne "YES") { Fail "Cancelled. Nothing changed." }

# ---- programs ----
Step "Checking programs"
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Fail "Git is missing - use 9 - 1 first." }
$py = $null
foreach ($c in @(@("py", "-3.12"), @("py", "-3.13"), @("py", "-3.11"), @("python"))) {
    try { & $c[0] $c[1..9] -c "import sys; sys.exit(0 if sys.version_info>=(3,11) else 1)" 2>$null; if ($LASTEXITCODE -eq 0) { $py = $c; break } } catch {}
}
if (-not $py) { Fail "Python 3.11+ is missing - use 9 - 1 first." }
$pgctl = Get-ChildItem "C:\Program Files\PostgreSQL\*\bin\pg_ctl.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -First 1
if (-not $pgctl) { Fail "PostgreSQL is missing - use 9 - 1 first." }
$PgBin = $pgctl.DirectoryName
Ok "Git, Python, PostgreSQL ($PgBin)"

# ---- 1. code ----
Step "Code"
if (Test-Path (Join-Path $App "main.py")) {
    Ok "Code already in $App - kept as it is"
} else {
    if ((Test-Path $App) -and (Get-ChildItem $App -Force | Select-Object -First 1)) { Fail "$App exists but is not the app. Move it away first." }
    $br = (Read-Host "  GitHub branch [staging]").Trim(); if (-not $br) { $br = "staging" }
    git clone -b $br $Repo $App
    if ($LASTEXITCODE -ne 0) { Fail "Could not download the code. Check the internet and your GitHub sign-in." }
    Ok "Downloaded branch $br"
}

# ---- 2. python ----
Step "Python packages (a few minutes the first time)"
$VPy = Join-Path $App "venv\Scripts\python.exe"
if (-not (Test-Path $VPy)) { & $py[0] $py[1..9] -m venv (Join-Path $App "venv"); if (-not (Test-Path $VPy)) { Fail "Could not create the Python environment." } }
& $VPy -m pip install -q --upgrade pip
& $VPy -m pip install -q -r (Join-Path $App "requirements.txt")
if ($LASTEXITCODE -ne 0) { Fail "pip install failed - check the internet and try again." }
Ok "Ready"

# ---- 3. database server + database ----
Step "Staging database (port $Port)"
$paths = Join-Path $Root "staging_paths.bat"
$superFile = Join-Path $Root "staging_db_superuser_password.txt"
$PgData = Join-Path $Root "pgdata"
if (Test-Path $paths) {
    $cfg = @{}; Get-Content $paths | ForEach-Object { if ($_ -match '^set "(\w+)=(.*)"$') { $cfg[$Matches[1]] = $Matches[2] } }
    $PgBin = $cfg["PGBIN"]; $PgData = $cfg["PGDATA_DIR"]; $Port = $cfg["PGPORT_STAGING"]
}
if (-not (Test-Path (Join-Path $PgData "PG_VERSION"))) {
    $super = NewSecret 24
    $pw = Join-Path $env:TEMP "oxypc_pw.txt"; Set-Content -Path $pw -Value $super -NoNewline
    & (Join-Path $PgBin "initdb.exe") -D $PgData -U postgres --pwfile=$pw -A scram-sha-256 -E UTF8 | Out-Null
    $initOk = ($LASTEXITCODE -eq 0); Remove-Item $pw -Force
    if (-not $initOk) { Fail "initdb failed - could not create the database folder." }
    Set-Content -Path $superFile -Value "postgres superuser password for STAGING db only (port $Port): $super"
    Ok "New database folder $PgData"
}
@("set `"PGBIN=$PgBin`"", "set `"PGDATA_DIR=$PgData`"", "set `"PGPORT_STAGING=$Port`"") | Set-Content $paths
& (Join-Path $PSScriptRoot "ensure_db.ps1") | Out-Host
if ($LASTEXITCODE -ne 0) { Fail "The staging database would not start (see pgdata.log)." }
if (-not (Test-Path $superFile)) { Fail "staging_db_superuser_password.txt is missing." }
$env:PGPASSWORD = ((Get-Content $superFile -Raw) -split ': ')[-1].Trim()
$Psql = Join-Path $PgBin "psql.exe"
$su = @("-U", "postgres", "-h", "localhost", "-p", $Port)

$envFile = Join-Path $App ".env"
if (Test-Path $envFile) {
    Ok "app\.env already exists - kept as it is (database not recreated)"
} else {
    $dbPass = NewSecret 24
    $exists = "$(& $Psql @su -tAc "SELECT 1 FROM pg_roles WHERE rolname='oxypc_staging'")".Trim()
    if ($exists -eq "1") { & $Psql @su -q -c "ALTER ROLE oxypc_staging LOGIN PASSWORD '$dbPass';" }
    else { & $Psql @su -q -c "CREATE ROLE oxypc_staging LOGIN PASSWORD '$dbPass';" }
    $hasDb = "$(& $Psql @su -tAc "SELECT 1 FROM pg_database WHERE datname='oxypc_staging'")".Trim()
    if ($hasDb -ne "1") { & $Psql @su -q -c "CREATE DATABASE oxypc_staging OWNER oxypc_staging ENCODING 'UTF8' TEMPLATE template0;" }
    if ($LASTEXITCODE -ne 0) { $env:PGPASSWORD = $null; Fail "Could not create the staging database." }
    @(
        "# This PC's staging settings - made by OxyPC_Staging.bat. Never commit this file.",
        "OXYPC_DATABASE_URL=postgresql+asyncpg://oxypc_staging:$dbPass@localhost:$Port/oxypc_staging",
        "OXYPC_SECRET_KEY=$(NewHex 32)",
        "OXYPC_API_KEY=$(NewHex 24)",
        "OXYPC_HOST=0.0.0.0",
        "OXYPC_PORT=8001",
        "OXYPC_COOKIE_SECURE=0"
    ) | Set-Content -Path $envFile -Encoding ASCII
    Ok "Database oxypc_staging and app\.env created"
}
$env:PGPASSWORD = $null

# ---- 4. tables + first admin ----
Step "Creating tables and the first admin login (you choose the password)"
Push-Location $App
& $VPy setup_db.py
$setupOk = ($LASTEXITCODE -eq 0)
Pop-Location
if (-not $setupOk) { Fail "Database setup did not finish - see the messages above." }

Write-Host ""
Write-Host "  DONE. Pick 1 to start staging, then sign in with the admin login you just made." -ForegroundColor Green
Write-Host "  Want real data? Pick 2 (copy from production) or 6 (load a downloaded backup)."
