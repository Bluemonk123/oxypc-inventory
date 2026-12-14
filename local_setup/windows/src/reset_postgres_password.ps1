<#
  Resets the password of the local PostgreSQL 'postgres' superuser on THIS PC.
  Use only when nobody knows it. Runs as administrator from OxyPC_Staging.bat (9 - 4).

  How: temporarily allows password-free logins from this PC only (pg_hba.conf "trust"),
  sets the new password, then ALWAYS restores the original pg_hba.conf and restarts.
  Other database users and all data are left untouched.
#>
$ErrorActionPreference = "Continue"

function Fail($m) { Write-Host ""; Write-Host "FAILED: $m" -ForegroundColor Red; exit 1 }

$svc = Get-CimInstance Win32_Service | Where-Object { $_.Name -like "postgresql*" } | Select-Object -First 1
if (-not $svc) { Fail "No PostgreSQL Windows service found on this PC." }
if ($svc.PathName -cnotmatch '-D\s+"?([^"]+?)"?(\s+-|\s*$)') { Fail "Could not find the data folder in: $($svc.PathName)" }
$DataDir = $Matches[1]
$Hba     = Join-Path $DataDir "pg_hba.conf"
$Backup  = "$Hba.oxypc-backup"
$BinDir  = Split-Path ($svc.PathName -replace '^"?([^"]+?pg_ctl\.exe)"?.*$', '$1')
$Psql    = Join-Path $BinDir "psql.exe"
Write-Host "PostgreSQL service : $($svc.Name)"
Write-Host "Data folder        : $DataDir"
if (-not (Test-Path $Hba))  { Fail "pg_hba.conf not found at $Hba" }
if (-not (Test-Path $Psql)) { Fail "psql.exe not found at $Psql" }

$p1 = Read-Host "Choose a NEW password for 'postgres'" -AsSecureString
$p2 = Read-Host "Type it again" -AsSecureString
$b  = [Runtime.InteropServices.Marshal]
$s1 = $b::PtrToStringAuto($b::SecureStringToBSTR($p1))
$s2 = $b::PtrToStringAuto($b::SecureStringToBSTR($p2))
if ($s1 -ne $s2)      { Fail "Passwords did not match. Nothing was changed." }
if ($s1.Length -lt 6) { Fail "Use at least 6 characters. Nothing was changed." }
$sqlPass = $s1.Replace("'", "''")

Copy-Item $Hba $Backup -Force
try {
    # Only loopback lines (127.0.0.1, ::1, local) are switched to trust.
    $lines = Get-Content $Hba
    $tmp = foreach ($l in $lines) {
        if ($l -match '^\s*(local|host)\s' -and ($l -match '^\s*local\s' -or $l -match '127\.0\.0\.1/32|::1/128')) {
            $l -replace '(scram-sha-256|md5|password)\s*$', 'trust'
        } else { $l }
    }
    Set-Content -Path $Hba -Value $tmp -Encoding ASCII
    Write-Host "Restarting PostgreSQL (temporary)..."
    Restart-Service -Name $svc.Name -Force
    Start-Sleep -Seconds 3

    $env:PGPASSWORD = $null
    & $Psql -U postgres -h 127.0.0.1 -w -c "ALTER USER postgres WITH PASSWORD '$sqlPass';"
    $ok = ($LASTEXITCODE -eq 0)
}
finally {
    Copy-Item $Backup $Hba -Force
    Write-Host "Original security settings restored. Restarting PostgreSQL..."
    Restart-Service -Name $svc.Name -Force
}

if ($ok) {
    Write-Host ""
    Write-Host "DONE. The 'postgres' password is changed. Keep it somewhere safe." -ForegroundColor Green
    Write-Host "Use this new password wherever PostgreSQL asks for the postgres user."
} else {
    Fail "Could not change the password (see error above). Original settings were restored."
}
