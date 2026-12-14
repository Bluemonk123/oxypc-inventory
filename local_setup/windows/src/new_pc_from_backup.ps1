<#
  One-time: sets up staging on this PC from a staging backup zip
  (OxyPC_Staging_Backup_<date>.zip, made with option 5 on any PC).
  Unzips it to a temporary folder and runs the restore that is inside the zip.
  Staging always ends up in Documents\OxyPC-Staging.
#>
$ErrorActionPreference = "Continue"
$Root = $env:OXYPC_STAGING_ROOT.TrimEnd("\")
function Fail($m) { Write-Host ""; Write-Host "STOPPED: $m" -ForegroundColor Red; exit 1 }

$places = @(
    (Join-Path $Root "OxyPC-Staging-Backups"),
    (Join-Path $env:USERPROFILE "Downloads"),
    $Root
)
$zip = $places | ForEach-Object { Get-ChildItem -Path $_ -Filter "OxyPC_Staging_Backup_*.zip" -ErrorAction SilentlyContinue } |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1

Write-Host ""
if ($zip) {
    Write-Host "  Newest backup found: $($zip.FullName)"
    Write-Host "  ($([math]::Round($zip.Length/1MB,1)) MB, $($zip.LastWriteTime))"
    $other = Read-Host "  Press Enter to use it, or paste the full path of another backup zip"
    if ($other.Trim()) { $zip = Get-Item -LiteralPath $other.Trim().Trim('"') -ErrorAction SilentlyContinue }
} else {
    Write-Host "  No OxyPC_Staging_Backup_*.zip found in OxyPC-Staging-Backups or Downloads."
    $p = Read-Host "  Paste the full path of the backup zip"
    if ($p.Trim()) { $zip = Get-Item -LiteralPath $p.Trim().Trim('"') -ErrorAction SilentlyContinue }
}
if (-not $zip) { Fail "No backup zip chosen. Nothing changed." }

$work = Join-Path $env:TEMP ("oxypc_restore_{0}" -f (Get-Date -Format "yyyyMMddHHmmss"))
Write-Host ""
Write-Host "==> Unzipping (a minute)" -ForegroundColor Cyan
try { Expand-Archive -LiteralPath $zip.FullName -DestinationPath $work -Force } catch { Fail "Could not unzip: $_" }
$restore = Get-ChildItem -Path $work -Filter "RESTORE_ON_WINDOWS.bat" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $restore) { Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue; Fail "This zip has no RESTORE_ON_WINDOWS.bat - it is not a staging backup." }

Write-Host "==> Running the restore from the backup (it asks you to type YES)" -ForegroundColor Cyan
Start-Process -FilePath "cmd.exe" -ArgumentList "/c", "`"$($restore.FullName)`"" -WorkingDirectory $restore.DirectoryName -Wait -NoNewWindow
Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue

# Put this launcher into the staging folder if it is not there yet
$target = Join-Path $env:USERPROFILE "Documents\OxyPC-Staging"
$me = $env:OXY_SELF
$copy = Join-Path $target (Split-Path $me -Leaf)
if ((Test-Path $target) -and -not (Test-Path $copy)) {
    Copy-Item -LiteralPath $me -Destination $copy
    Write-Host "    OK  Launcher copied to $copy" -ForegroundColor Green
}
Write-Host ""
Write-Host "  Next: open $copy and pick 1 (Start staging)." -ForegroundColor Green
