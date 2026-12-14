<#
  One-time: installs the programs staging needs, only the ones that are missing.
  Uses winget (Windows' own installer). Asks before installing anything.
#>
$ErrorActionPreference = "Continue"
function Ok($m)   { Write-Host "    OK       $m" -ForegroundColor Green }
function Miss($m) { Write-Host "    MISSING  $m" -ForegroundColor Yellow }

Write-Host ""
Write-Host "  Checking the programs staging needs..." -ForegroundColor Cyan
$todo = @()

if (Get-Command git -ErrorAction SilentlyContinue) { Ok "Git" } else { Miss "Git"; $todo += @{ Name = "Git"; Id = "Git.Git" } }

$py = $false
foreach ($c in @(@("py", "-3.12"), @("py", "-3.13"), @("py", "-3.11"), @("python"))) {
    try {
        & $c[0] $c[1..9] -c "import sys; sys.exit(0 if sys.version_info>=(3,11) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) { $py = $true; break }
    } catch {}
}
if ($py) { Ok "Python 3.11 or newer" } else { Miss "Python 3.12"; $todo += @{ Name = "Python 3.12"; Id = "Python.Python.3.12" } }

$pg = Get-ChildItem "C:\Program Files\PostgreSQL\*\bin\pg_ctl.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
if ($pg) { Ok "PostgreSQL ($($pg.Directory.Parent.Name))" } else { Miss "PostgreSQL 18"; $todo += @{ Name = "PostgreSQL 18"; Id = "PostgreSQL.PostgreSQL.18" } }

if (Get-Command node -ErrorAction SilentlyContinue) { Ok "Node.js (only for Claude Code)" } else { Miss "Node.js (only for Claude Code)"; $todo += @{ Name = "Node.js LTS"; Id = "OpenJS.NodeJS.LTS" } }

if (Get-Command ssh -ErrorAction SilentlyContinue) { Ok "ssh / scp (for copying data from the servers)" }
else {
    Miss "ssh / scp"
    Write-Host "             Windows Settings > System > Optional features > Add 'OpenSSH Client'." -ForegroundColor Yellow
}

if ($todo.Count -eq 0) {
    Write-Host ""
    Write-Host "  Everything needed is installed." -ForegroundColor Green
    exit 0
}

if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
    Write-Host ""
    Write-Host "  winget is not available. Install 'App Installer' from the Microsoft Store, then try again." -ForegroundColor Red
    exit 1
}

Write-Host ""
Write-Host "  Will download and install: $(($todo | ForEach-Object { $_.Name }) -join ', ')"
$ans = Read-Host "  Type Y to install them"
if ($ans -notmatch '^[Yy]') { Write-Host "  Nothing installed."; exit 0 }

foreach ($t in $todo) {
    Write-Host ""
    Write-Host "==> Installing $($t.Name)" -ForegroundColor Cyan
    winget install -e --id $t.Id --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE -ne 0) {
        Write-Host "    $($t.Name) did not install. Try in a terminal:  winget search $($t.Name.Split(' ')[0])" -ForegroundColor Yellow
    }
}
Write-Host ""
Write-Host "  Done. Close this window and open the launcher again so Windows sees the new programs." -ForegroundColor Green
Write-Host "  Next on a new PC: 9 - 3 (set up from a backup zip)."
