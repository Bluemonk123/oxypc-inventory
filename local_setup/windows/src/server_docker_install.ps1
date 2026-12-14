<#
  Installs or reinstalls OxyPC on a Linux (Ubuntu) server with Docker.
  Sends oxypc-docker-install.sh to the server and runs it there over ssh.
  You type the server password when ssh asks; nothing is stored.
  It only creates or changes things named oxypc-* on that server.
#>
$ErrorActionPreference = "Continue"
function Fail($m) { Write-Host ""; Write-Host "STOPPED: $m" -ForegroundColor Red; exit 1 }
if (-not (Get-Command ssh -ErrorAction SilentlyContinue)) { Fail "ssh is not available on this PC (9 - 1 shows how to add it)." }
$Script = Join-Path $PSScriptRoot "oxypc-docker-install.sh"
if (-not (Test-Path $Script)) { Fail "oxypc-docker-install.sh is missing." }

Write-Host ""
Write-Host "  Install / reinstall OxyPC on a Linux server (Docker)" -ForegroundColor Yellow
Write-Host "  What it does on the server: installs Docker if missing, downloads the code"
Write-Host "  from GitHub into /opt/oxypc, starts the oxypc-db and oxypc-app containers,"
Write-Host "  and (optional) sets up the 2-minute auto-update."
Write-Host ""
$login = (Read-Host "  Server login, for example ciuser@172.16.20.28").Trim()
if ($login -notmatch '^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+$') { Fail "That is not a login like user@server. Nothing changed." }
$port = (Read-Host "  Port people will open in the browser [8002]").Trim()
if (-not $port) { $port = "8002" }
if ($port -notmatch '^\d{2,5}$') { Fail "Port must be a number. Nothing changed." }
$branch = (Read-Host "  GitHub branch: staging (= app.oxypc.com code) or main [staging]").Trim()
if (-not $branch) { $branch = "staging" }
if ($branch -notin @("staging", "main")) { Fail "Branch must be staging or main. Nothing changed." }
$auto = (Read-Host "  Auto-update from GitHub every 2 minutes? [Y/n]").Trim()
$autoVal = if ($auto -match '^[Nn]') { "no" } else { "yes" }

Write-Host ""
Write-Host "  Server : $login"
Write-Host "  Port   : $port     Branch: $branch     Auto-update: $autoVal"
if ((Read-Host "  Type YES to continue") -ne "YES") { Fail "Cancelled. Nothing changed." }

Write-Host ""
Write-Host "==> Sending the install script (type the SERVER password)" -ForegroundColor Cyan
scp "$Script" "${login}:~/oxypc-docker-install.sh"
if ($LASTEXITCODE -ne 0) { Fail "Could not copy to the server. Nothing changed." }

Write-Host "==> Installing on the server (same password again; sudo may ask too)" -ForegroundColor Cyan
ssh -t $login "sed -i 's/\r$//' ~/oxypc-docker-install.sh && chmod +x ~/oxypc-docker-install.sh && PORT=$port BRANCH=$branch AUTODEPLOY=$autoVal ~/oxypc-docker-install.sh"
if ($LASTEXITCODE -ne 0) { Fail "The install did not finish - see the messages above." }
Write-Host ""
Write-Host "  DONE. Open http://<server address>:$port" -ForegroundColor Green
