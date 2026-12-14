<#
  OxyPC - copy data + attachments between Production, Staging and Local.

  Code moves with "push to staging" / "push to production".
  This tool moves everything else:
    - the database (all records)
    - attachments: uploads\ (photos, tickets, invoices, CRM files),
      static\stress_reports\ and private_uploads\ (partner payment proofs)

    Production = DRServer2       https://app.oxypc.com      (ciuser@172.16.20.28)
    Staging    = 10.199.206.109  https://app.oxypc.org      (root@10.199.206.109)
    Local      = this PC         http://localhost:8001

  The server copied FROM is only read. The server copied TO is backed up on
  that server first (~/oxypc_<server>_before_<time>.dump / .files.tgz).

  Run OxyPC_Staging.bat, option 2 (Production -> this PC) or 7 (menu).
  Passwords are typed by you when ssh/scp ask; none are stored.
#>
$ErrorActionPreference = "Continue"
$Root = $env:OXYPC_STAGING_ROOT.TrimEnd("\")
$App = Join-Path $Root "app"

$Servers = @{
    production = @{ Name = "PRODUCTION (DRServer2, app.oxypc.com)";       Login = "ciuser@172.16.20.28" }
    staging    = @{ Name = "STAGING (10.199.206.109, app.oxypc.org)";     Login = "root@10.199.206.109" }
}
$ExportSh  = Join-Path $PSScriptRoot "oxypc_server_export.sh"
$RestoreSh = Join-Path $PSScriptRoot "oxypc_server_restore.sh"
$FileDirs  = @("uploads", "static\stress_reports", "private_uploads")

function Fail($m) { Write-Host ""; Write-Host "STOPPED: $m" -ForegroundColor Red; exit 1 }
function Step($m) { Write-Host ""; Write-Host "==> $m" -ForegroundColor Cyan }
function Ok($m)   { Write-Host "    OK  $m" -ForegroundColor Green }

# Networks (VPN / DR link) sometimes drop the first connection - retry up to 3
# times, but only when ssh/scp could not connect at all (exit code 255).
function Retry([scriptblock]$cmd, [string]$what) {
    for ($i = 1; $i -le 3; $i++) {
        & $cmd
        if ($LASTEXITCODE -eq 0) { return $true }
        if ($LASTEXITCODE -ne 255) { return $false }
        if ($i -lt 3) { Write-Host "    $what did not connect - trying again ($($i + 1)/3)" -ForegroundColor Yellow; Start-Sleep 3 }
    }
    return $false
}

if (-not (Get-Command ssh -ErrorAction SilentlyContinue)) { Fail "ssh is not available on this PC." }
if (-not (Get-Command tar -ErrorAction SilentlyContinue)) { Fail "tar is not available on this PC (needs Windows 10 or newer)." }
foreach ($f in @($ExportSh, $RestoreSh)) { if (-not (Test-Path $f)) { Fail "$(Split-Path $f -Leaf) is missing next to this script." } }

# ---------- MENU ----------
Write-Host ""
Write-Host "  OxyPC - copy data + attachments between servers" -ForegroundColor Yellow
Write-Host "  (Code moves with push commands, not with this tool.)" -ForegroundColor Yellow
Write-Host ""
Write-Host "   1  Production  ->  Staging"
Write-Host "   2  Staging     ->  Production          (overwrites the REAL data)"
Write-Host "   3  Production  ->  Staging + Local"
Write-Host "   4  Staging     ->  Production + Local  (overwrites the REAL data)"
Write-Host "   5  Production  ->  Local only (this PC)"
Write-Host "   0  Cancel"
Write-Host ""
if ($env:OXYPC_SYNC_CHOICE) { $choice = $env:OXYPC_SYNC_CHOICE; Write-Host "Choice: $choice" }
else { $choice = (Read-Host "Choose 1, 2, 3, 4, 5 or 0").Trim() }
switch ($choice) {
    "1" { $from = "production"; $to = "staging";    $toLocal = $false }
    "2" { $from = "staging";    $to = "production"; $toLocal = $false }
    "3" { $from = "production"; $to = "staging";    $toLocal = $true }
    "4" { $from = "staging";    $to = "production"; $toLocal = $true }
    "5" { $from = "production"; $to = $null;        $toLocal = $true }
    default { Fail "Cancelled. Nothing changed." }
}
$Src = $Servers[$from]; $Dst = if ($to) { $Servers[$to] } else { $null }

Write-Host ""
Write-Host "Copy FROM : $($Src.Name)  (only read, not changed)"
if ($Dst) { Write-Host "Copy TO   : $($Dst.Name)$(if ($toLocal) { ' and LOCAL (this PC)' })" }
else { Write-Host "Copy TO   : LOCAL (this PC) only - no server is changed" }
Write-Host "This REPLACES all data and attachments there. The server's current data is backed up on it first." -ForegroundColor Yellow
if ($to -eq "production") {
    Write-Host ""
    Write-Host "WARNING: PRODUCTION's real data will be replaced with Staging's data." -ForegroundColor Red
    Write-Host "Anything the team entered on app.oxypc.com that is not in Staging will be gone" -ForegroundColor Red
    Write-Host "(it stays only in the backup file on DRServer2). app.oxypc.com is offline for 2-3 minutes." -ForegroundColor Red
    $ans = Read-Host "Type OVERWRITE PRODUCTION to continue"
    if ($ans -ne "OVERWRITE PRODUCTION") { Fail "Cancelled. Nothing changed." }
} else {
    $ans = Read-Host "Type YES to continue"
    if ($ans -ne "YES") { Fail "Cancelled. Nothing changed." }
}

$Stamp  = Get-Date -Format "yyyyMMdd_HHmm"
$Remote = "/tmp/oxypc_sync_$Stamp.tgz"
# downloads go into one sub-folder so the staging folder stays clean
$DlDir  = Join-Path $Root "OxyPC-Staging-Backups\from-servers"
New-Item -ItemType Directory -Path $DlDir -Force | Out-Null
$Bundle = Join-Path $DlDir "oxypc_sync_${from}_$Stamp.tgz"

# ---------- 1. COPY FROM THE SOURCE SERVER (read only) ----------
# The export script is sent inside the ssh command (base64), so it is one
# password for this step instead of an extra upload.
$exportB64 = [Convert]::ToBase64String([byte[]]([IO.File]::ReadAllBytes($ExportSh) | Where-Object { $_ -ne 13 }))
Step "Making a copy on $($Src.Name) - database + attachments (type that server's password)"
$ok = Retry { ssh -t $Src.Login "echo $exportB64 | base64 -d > /tmp/oxypc_server_export.sh && bash /tmp/oxypc_server_export.sh $Stamp" } "Connection"
if (-not $ok) { Fail "Copy on $from failed. Nothing changed." }

Step "Downloading the copy to this PC (same password again)"
$ok = Retry { scp "$($Src.Login):$Remote" "$Bundle" } "Download"
if (-not $ok -or -not (Test-Path $Bundle)) { Fail "Download failed. Nothing changed." }
if ((Get-Item $Bundle).Length -lt 1MB) { Fail "Copy is too small: $Bundle" }
Ok "Copy ready: $(Split-Path $Bundle -Leaf) ($([math]::Round((Get-Item $Bundle).Length/1MB,1)) MB)"

# ---------- 2. LOAD INTO THE TARGET SERVER ----------
if ($Dst) {
Step "Uploading the copy to $($Dst.Name) (type that server's password)"
$ok = Retry { scp "$Bundle" "$RestoreSh" "$($Dst.Login):~/" } "Upload"
if (-not $ok) { Fail "Could not reach $to. Nothing changed there." }

Step "Loading into $($Dst.Name) (same password again)"
$name = Split-Path $Bundle -Leaf
$ok = Retry { ssh -t $Dst.Login "sed -i 's/\r$//' ~/oxypc_server_restore.sh && bash ~/oxypc_server_restore.sh ~/$name $to" } "Connection"
if (-not $ok) { Fail "Loading into $to did not finish - see the messages above." }
}

# ---------- 3. LOCAL (this PC) ----------
if ($toLocal) {
    Step "Loading into LOCAL (this PC)"
    $Work = Join-Path $DlDir "sync_work"
    if (Test-Path $Work) { Remove-Item $Work -Recurse -Force }
    New-Item -ItemType Directory -Path $Work | Out-Null
    tar -xzf "$Bundle" -C "$Work"
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path (Join-Path $Work "db.dump"))) { Fail "Could not open the copy." }

    # Database - the existing loader takes the newest .dump in this folder
    $Dump = Join-Path $DlDir "oxypc_${from}_$Stamp.dump"
    Move-Item (Join-Path $Work "db.dump") $Dump -Force
    (Get-Item $Dump).LastWriteTime = Get-Date
    $env:OXYPC_LOAD_CONFIRMED = "1"; $env:OXYPC_DUMP_FILE = $Dump
    & (Join-Path $PSScriptRoot "load_production_copy.ps1")
    $code = $LASTEXITCODE
    $env:OXYPC_LOAD_CONFIRMED = $null; $env:OXYPC_DUMP_FILE = $null
    if ($code -ne 0) { Fail "Loading the database into Local failed.$(if ($to) { " ($to is already done.)" })" }

    foreach ($d in $FileDirs) {
        $src = Join-Path $Work "files\$d"
        $dst = Join-Path $App $d
        New-Item -ItemType Directory -Path $dst -Force | Out-Null
        if (Test-Path $src) {
            robocopy "$src" "$dst" /MIR /XF .gitkeep /NFL /NDL /NJH /NJS /NP | Out-Null
            if ($LASTEXITCODE -ge 8) { Fail "Copying $d into Local failed." }
        }
        $n = (Get-ChildItem $dst -Recurse -File -ErrorAction SilentlyContinue | Measure-Object).Count
        Ok "$d : $n files"
    }
    Remove-Item $Work -Recurse -Force

    $listen = netstat -ano | Select-String ":8001 .*LISTENING"
    if ($listen) {
        (Get-Item (Join-Path $App "main.py")).LastWriteTime = Get-Date
        Ok "Local reloaded - http://localhost:8001"
    } else {
        Ok "Start Local with option 1 in the launcher"
    }
}

Write-Host ""
$dest = if ($to) { "$to$(if ($toLocal) { ' and Local' })" } else { "this PC" }
Write-Host "DONE. Data and attachments copied from $from to $dest." -ForegroundColor Green
Write-Host "Sign in with the usernames and passwords from $from."
