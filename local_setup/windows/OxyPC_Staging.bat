@echo off
:: ===========================================================================
::  OxyPC STAGING - ONE launcher for everything on this PC.
::  Double-click it and pick a number. It replaces all the old separate files
::  (RUN_STAGING, START_STAGING, STOP_STAGING, REFRESH_FROM_PRODUCTION,
::  LOAD_FROM_BACKUP, BACKUP_STAGING_DATA, SYNC_DATABASES, ALLOW_FIREWALL,
::  RESET_POSTGRES_PASSWORD, the .ps1 / .sh helpers and Claude Code - Free Tokens).
::  The helper scripts live inside this file and are unpacked to %TEMP% each run.
::  Keep next to it: app\, pgdata\, backup_kit\, OxyPC-Staging-Backups\,
::  staging_paths.bat and staging_db_superuser_password.txt (made by setup).
:: ===========================================================================
setlocal EnableExtensions
set "ROOT=%~dp0"
set "OXY_SELF=%~f0"
set "OXYPC_STAGING_ROOT=%~dp0"
set "OXY_TMP=%TEMP%\oxypc_launcher"
set "OXY_LNK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\OxyPC Staging.lnk"
set "OXY_PS=powershell -NoProfile -ExecutionPolicy Bypass -File"
cd /d "%ROOT%"
:: Started from inside the code (GitHub checkout: ...\local_setup\windows)?
:: Then put a copy in Documents\OxyPC-Staging and run that one instead.
if exist "%ROOT%..\..\main.py" if exist "%ROOT%..\..\local_setup" (
  if not exist "%USERPROFILE%\Documents\OxyPC-Staging" mkdir "%USERPROFILE%\Documents\OxyPC-Staging"
  if not exist "%USERPROFILE%\Documents\OxyPC-Staging\%~nx0" copy "%OXY_SELF%" "%USERPROFILE%\Documents\OxyPC-Staging\" >nul
  echo This launcher now lives in Documents\OxyPC-Staging - opening it from there.
  start "" "%USERPROFILE%\Documents\OxyPC-Staging\%~nx0" %*
  exit /b 0
)
call :oxy_extract
if errorlevel 1 (echo Could not unpack the helper scripts into %OXY_TMP%. & pause & exit /b 1)

if /i "%~1"=="auto"     goto oxy_auto
if /i "%~1"=="serve"    goto oxy_serve
if /i "%~1"=="firewall" goto oxy_firewall_admin
if /i "%~1"=="pgreset"  goto oxy_pgreset_admin

:oxy_menu
title OxyPC STAGING - launcher
cls
set "S_APP=stopped" & set "S_DB=stopped" & set "S_AUTO=OFF" & set "S_CODE=-" & set "S_SYNC=not recorded yet"
if exist "%ROOT%last_claude_sync.txt" set /p S_SYNC=<"%ROOT%last_claude_sync.txt"
netstat -ano | findstr /r /c:":8001 .*LISTENING" >nul && set "S_APP=RUNNING"
if exist "%ROOT%staging_paths.bat" call :oxy_dbstatus
if exist "%OXY_LNK%" set "S_AUTO=ON"
if exist "%ROOT%app\.git" for /f "delims=" %%v in ('git -C "%ROOT%app" log -1 --format^="%%h  %%cr" 2^>nul') do set "S_CODE=%%v"
echo.
echo   ===========================================================
echo     OxyPC STAGING  (this PC)          http://localhost:8001
echo   ===========================================================
echo     App: %S_APP%    Database: %S_DB%    Auto-start: %S_AUTO%
echo     Code: %S_CODE%
echo     Last synced from Claude: %S_SYNC%
echo   -----------------------------------------------------------
echo     EVERY DAY
echo      1  Start staging  (code as it is on this PC)
echo      2  Copy live data from PRODUCTION to this PC
echo      3  Stop staging  (app + database)
echo      4  Open staging in the browser
echo.
echo     DATA
echo      5  Back up staging  (one zip: database + uploads + code)
echo      6  Load a downloaded backup file  (oxypc_*.sql.gz)
echo      7  Copy data between servers  (Production / Staging server / this PC)
echo.
echo     SETTINGS AND ONE-TIME SETUP
echo      8  Auto-start when Windows starts  (now %S_AUTO%)
echo      9  One-time setup  (install programs, firewall, new PC, server...)
echo      U  Get the latest code from GitHub  (only when you want it)
echo      C  Open Claude Code  (free tokens)
echo      0  Exit
echo   ===========================================================
choice /C 1234567890CU /N /M "    Pick one: "
goto oxy_pick_%errorlevel%
:oxy_pick_1
call :oxy_start
goto oxy_menu
:oxy_pick_2
call :oxy_copy_live
goto oxy_menu
:oxy_pick_3
call :oxy_stop
goto oxy_menu
:oxy_pick_4
start "" "http://localhost:8001"
goto oxy_menu
:oxy_pick_5
call :oxy_runps backup_staging.ps1
goto oxy_menu
:oxy_pick_6
call :oxy_runps load_from_backup.ps1
goto oxy_menu
:oxy_pick_7
call :oxy_runps sync_databases.ps1
goto oxy_menu
:oxy_pick_8
call :oxy_autostart
goto oxy_menu
:oxy_pick_9
call :oxy_setup_menu
goto oxy_menu
:oxy_pick_10
exit /b 0
:oxy_pick_11
call :oxy_claude
goto oxy_menu
:oxy_pick_12
call :oxy_need_setup && call :oxy_update_code
pause
goto oxy_menu
:oxy_pick_0
:oxy_pick_255
goto oxy_menu

:: ---------------------------------------------------------------------------
:oxy_setup_menu
cls
echo.
echo   ===========================================================
echo     ONE-TIME SETUP
echo   ===========================================================
echo      1  Install missing programs  (Git, Python 3.12, PostgreSQL, Node.js)
echo      2  Let office PCs open staging  (firewall, port 8001 - asks admin)
echo      3  Set up staging on a NEW PC from a backup zip
echo      4  Reset the local PostgreSQL 'postgres' password  (asks admin)
echo      5  Install / reinstall the app on a Linux server  (Docker)
echo      6  Fresh install from GitHub  (empty database, no backup needed)
echo      0  Back
echo   ===========================================================
choice /C 1234560 /N /M "    Pick one: "
goto oxy_set_%errorlevel%
:oxy_set_1
call :oxy_runps install_programs.ps1
goto oxy_setup_menu
:oxy_set_2
call :oxy_elevate firewall
goto oxy_setup_menu
:oxy_set_3
call :oxy_runps new_pc_from_backup.ps1
goto oxy_setup_menu
:oxy_set_4
call :oxy_elevate pgreset
goto oxy_setup_menu
:oxy_set_5
call :oxy_runps server_docker_install.ps1
goto oxy_setup_menu
:oxy_set_6
call :oxy_runps fresh_install.ps1
goto oxy_setup_menu
:oxy_set_0
:oxy_set_255
:oxy_set_7
exit /b 0

:: ---------------------------------------------------------------------------
:: 1  Start with the code as it is on this PC (Claude copies new changes here
::    directly; GitHub is only updated on "push"), in its own window.
::    U (oxy_update_code) gets GitHub's latest when wanted.
:oxy_start
call :oxy_need_setup || exit /b 1
netstat -ano | findstr /r /c:":8001 .*LISTENING" >nul
if not errorlevel 1 (
  echo.
  echo   Staging is already running - it reloads changed code by itself.
  echo   Open http://localhost:8001 and press Ctrl+F5.
  pause
  exit /b 0
)
start "OxyPC STAGING server (port 8001)" "%OXY_SELF%" serve
echo.
echo   Staging is starting in its own window - keep that window open.
timeout /t 6 >nul
start "" "http://localhost:8001"
exit /b 0

:oxy_update_code
pushd "%ROOT%app"
set "BR=" & set "OLDREQ=" & set "NEWREQ=" & set "HOLD="
for /f %%b in ('git rev-parse --abbrev-ref HEAD') do set "BR=%%b"
for /f %%h in ('git rev-parse HEAD:requirements.txt 2^>nul') do set "OLDREQ=%%h"
echo.
echo   Getting the latest code from GitHub (%BR%)...
git fetch origin %BR%
if errorlevel 1 (
  echo   Could not reach GitHub - using the code already here.
  popd & exit /b 0
)
:: A changed or new file that differs from GitHub = a test change still
:: waiting for "push". Then the update is skipped this time.
for /f "delims=" %%f in ('git diff --name-only HEAD') do (
  git diff --quiet origin/%BR% -- "%%f" || set "HOLD=1"
)
for /f "delims=" %%f in ('git ls-files --others --exclude-standard') do (
  git cat-file -e "origin/%BR%:%%f" 2>nul || set "HOLD=1"
)
if defined HOLD (
  echo   Test changes here are not on GitHub yet, so they are kept and the
  echo   update is skipped this time. Once they are pushed, the next run updates.
  popd & exit /b 0
)
git reset --hard origin/%BR% >nul
if errorlevel 1 (
  echo   Update failed - using the code already here.
  popd & exit /b 0
)
for /f %%h in ('git rev-parse HEAD:requirements.txt 2^>nul') do set "NEWREQ=%%h"
if not "%OLDREQ%"=="%NEWREQ%" (
  echo   New Python packages needed - installing...
  venv\Scripts\python.exe -m pip install -r requirements.txt --quiet
)
echo   Code is now at:
git log -1 --format="    %%h  %%s  (%%cr)"
popd
exit /b 0

:: Server window (opened by option 1, auto-start, or after loading data)
:oxy_serve
title OxyPC STAGING server (port 8001)
call :oxy_need_setup || exit /b 1
%OXY_PS% "%OXY_TMP%\ensure_db.ps1"
if errorlevel 1 (pause & exit /b 1)
cd /d "%ROOT%app"
echo ================================================
echo   OxyPC Inventory - STAGING      http://localhost:8001
echo   Keep this window open. Code changes load by themselves.
echo   To stop: close this window, or use option 3 in the launcher.
echo ================================================
venv\Scripts\python.exe -m uvicorn main:app --host 0.0.0.0 --port 8001 --reload --reload-exclude venv --reload-exclude uploads --reload-exclude __pycache__
echo.
echo Staging app stopped.
pause
exit /b 0

:: Auto-start at Windows sign-in (Startup shortcut, minimized window)
:oxy_auto
title OxyPC STAGING server (port 8001)
call :oxy_need_setup || exit /b 1
netstat -ano | findstr /r /c:":8001 .*LISTENING" >nul && exit /b 0
goto oxy_serve

:: ---------------------------------------------------------------------------
:: 2  Copy live data: Production -> this PC (database + attachments)
:oxy_copy_live
call :oxy_need_setup || exit /b 1
set "OXYPC_SYNC_CHOICE=5"
call :oxy_runps sync_databases.ps1
set "OXYPC_SYNC_CHOICE="
exit /b 0

:: 3  Stop app + database
:oxy_stop
echo.
echo   Stopping the staging app...
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter 'Name=''python.exe''' | Where-Object { $_.CommandLine -match 'uvicorn' -and $_.CommandLine -match '8001' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; Get-NetTCPConnection -LocalPort 8001 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }"
if not exist "%ROOT%staging_paths.bat" (echo   Staging is not set up on this PC. & pause & exit /b 0)
call "%ROOT%staging_paths.bat"
echo   Stopping the staging database...
"%PGBIN%\pg_ctl.exe" stop -D "%PGDATA_DIR%" -m fast
echo   Done.
pause
exit /b 0

:: 8  Auto-start on/off
:oxy_autostart
if exist "%OXY_LNK%" (
  del "%OXY_LNK%"
  echo.
  echo   Auto-start is now OFF.
) else (
  powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:OXY_LNK); $s.TargetPath=$env:OXY_SELF; $s.Arguments='auto'; $s.WorkingDirectory=$env:OXYPC_STAGING_ROOT; $s.WindowStyle=7; $s.Description='OxyPC staging server'; $s.Save()"
  echo.
  echo   Auto-start is now ON. When you sign in to Windows, staging starts in a
  echo   minimized window. If you move this file, turn
  echo   auto-start OFF and ON again.
)
pause
exit /b 0

:: ---------------------------------------------------------------------------
:: Admin-only jobs: this file restarts itself "as administrator"
:oxy_elevate
powershell -NoProfile -Command "try { Start-Process -FilePath $env:OXY_SELF -ArgumentList '%~1' -Verb RunAs -ErrorAction Stop } catch { Write-Host '  Cancelled - Windows did not get administrator permission.' -ForegroundColor Yellow; exit 1 }"
if not errorlevel 1 (echo. & echo   Continues in the new administrator window.)
pause
exit /b 0

:oxy_firewall_admin
title OxyPC - firewall for staging
net session >nul 2>&1 || (echo Needs administrator. & pause & exit /b 1)
netsh advfirewall firewall delete rule name="OxyPC Staging 8001" >nul 2>&1
netsh advfirewall firewall add rule name="OxyPC Staging 8001" dir=in action=allow protocol=TCP localport=8001 profile=domain,private
echo.
echo Done. Office PCs can now open http://^<this-PC-IP^>:8001  (private and domain networks only).
pause
exit /b 0

:oxy_pgreset_admin
title OxyPC - reset local PostgreSQL password
net session >nul 2>&1 || (echo Needs administrator. & pause & exit /b 1)
%OXY_PS% "%OXY_TMP%\reset_postgres_password.ps1"
pause
exit /b 0

:: ---------------------------------------------------------------------------
:: C  Claude Code on FreeLLMAPI (same as the old "Claude Code - Free Tokens.bat")
:oxy_claude
setlocal
title Claude Code on FreeLLMAPI (OxyPC staging)
set "APPDIR=%ROOT%app"
set "FREELLMAPI_URL="
echo Looking for FreeLLMAPI...
for %%P in (31415 31416 31417 31418 31419 31420 3001) do (
  if not defined FREELLMAPI_URL (
    for /f %%C in ('curl -s -o nul -m 3 -w "%%{http_code}" http://127.0.0.1:%%P/v1/models 2^>nul') do (
      if not "%%C"=="000" set "FREELLMAPI_URL=http://127.0.0.1:%%P"
    )
  )
)
if not defined FREELLMAPI_URL (
  echo.
  echo  FreeLLMAPI is not running. Open the FreeLLMAPI app ^(Start menu^), wait until its window
  echo  shows the dashboard, then pick C again.
  pause & endlocal & exit /b 1
)
echo Found FreeLLMAPI at %FREELLMAPI_URL%
where npx >nul 2>nul
if errorlevel 1 (
  echo.
  echo  Node.js is not installed ^(needed for the launcher^). Use 9 - 1 to install it, then pick C again.
  pause & endlocal & exit /b 1
)
where claude >nul 2>nul
if errorlevel 1 (
  echo.
  echo  Claude Code is not installed. Installing it now with npm...
  call npm install -g @anthropic-ai/claude-code
  where claude >nul 2>nul || (echo  Claude Code install failed. & pause & endlocal & exit /b 1)
)
if "%FREELLMAPI_API_KEY%"=="" (
  echo.
  echo  Paste your FreeLLMAPI unified key ^(dashboard - Keys page, starts with freellmapi-^)
  set /p FREELLMAPI_API_KEY=Key:
)
if "%FREELLMAPI_API_KEY%"=="" (echo No key entered. & pause & endlocal & exit /b 1)
setx FREELLMAPI_API_KEY "%FREELLMAPI_API_KEY%" >nul
cd /d "%APPDIR%" || (echo App folder not found: %APPDIR% & pause & endlocal & exit /b 1)
echo.
echo Starting Claude Code in %APPDIR% on free models.
echo Type  /resume  inside Claude Code to reopen an earlier chat.
echo.
call npx -y freellmapi@0.8.2 launch
pause
cd /d "%ROOT%"
endlocal
exit /b 0

:: ---------------------------------------------------------------------------
:: helpers
:oxy_runps
%OXY_PS% "%OXY_TMP%\%~1"
echo.
pause
exit /b 0

:oxy_dbstatus
call "%ROOT%staging_paths.bat"
if exist "%PGBIN%\pg_isready.exe" "%PGBIN%\pg_isready.exe" -h localhost -p %PGPORT_STAGING% -q && set "S_DB=RUNNING"
exit /b 0

:oxy_need_setup
if not exist "%ROOT%app\venv\Scripts\python.exe" goto oxy_not_setup
if not exist "%ROOT%staging_paths.bat" goto oxy_not_setup
exit /b 0
:oxy_not_setup
echo.
echo   Staging is not set up on this PC yet. Use 9 (One-time setup): 1, then 6 (or 3 with a backup zip).
pause
exit /b 1

:oxy_extract
if not exist "%OXY_TMP%" mkdir "%OXY_TMP%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$t=[IO.File]::ReadAllText($env:OXY_SELF); $n=0; foreach($m in [regex]::Matches($t,'(?ms)^<<<OXY-FILE (\S+)>>>\r?\n(.*?)^<<<OXY-END>>>')){ $name=$m.Groups[1].Value; $c=$m.Groups[2].Value; if($name -like '*.sh'){ $c=$c.Replace([string][char]13,'') }; [IO.File]::WriteAllText((Join-Path $env:OXY_TMP $name),$c); $n++ }; if($n -lt 13){ exit 1 }"
exit /b %errorlevel%

:: ===========================================================================
::  Everything below is never run by Windows directly. These are the helper
::  scripts, unpacked to %TEMP%\oxypc_launcher each time this file starts.
:: ===========================================================================
<<<OXY-FILE backup_staging.ps1>>>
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
<<<OXY-END>>>
<<<OXY-FILE ensure_db.ps1>>>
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
<<<OXY-END>>>
<<<OXY-FILE fresh_install.ps1>>>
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
<<<OXY-END>>>
<<<OXY-FILE install_programs.ps1>>>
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
<<<OXY-END>>>
<<<OXY-FILE load_from_backup.ps1>>>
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
<<<OXY-END>>>
<<<OXY-FILE load_production_copy.ps1>>>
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
<<<OXY-END>>>
<<<OXY-FILE new_pc_from_backup.ps1>>>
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
<<<OXY-END>>>
<<<OXY-FILE reset_postgres_password.ps1>>>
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
<<<OXY-END>>>
<<<OXY-FILE server_docker_install.ps1>>>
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
<<<OXY-END>>>
<<<OXY-FILE sync_databases.ps1>>>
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
<<<OXY-END>>>
<<<OXY-FILE oxypc_server_export.sh>>>
#!/bin/bash
# Runs ON the server being copied FROM (Production = DRServer2, or Staging = 10.199).
#   bash oxypc_server_export.sh <stamp>
# Read only: makes /tmp/oxypc_sync_<stamp>.tgz = database copy + attachments
# (uploads, stress reports, partner payment proofs). Nothing on the server changes.
set -e
STAMP="$1"
D="/tmp/oxypc_sync_$STAMP"
OUT="/tmp/oxypc_sync_$STAMP.tgz"
sudo rm -rf "$D"; mkdir -p "$D/files/static"
if sudo docker ps -a --format '{{.Names}}' | grep -qx oxypc-db; then
  sudo docker exec oxypc-db pg_dump -U oxypc_user -d oxypc_db -Fc > "$D/db.dump"
else
  sudo -u postgres pg_dump -d oxypc_db -Fc > "$D/db.dump"
fi
[ "$(head -c 5 "$D/db.dump")" = "PGDMP" ] || { echo "STOPPED: database copy failed."; exit 1; }
for p in uploads static/stress_reports private_uploads; do
  sudo docker cp "oxypc-app:/app/$p" "$D/files/$p" 2>/dev/null || true
done
sudo tar czf "$OUT" -C "$D" .
sudo rm -rf "$D"
sudo chmod 644 "$OUT"
ls -lh "$OUT"
<<<OXY-END>>>
<<<OXY-FILE oxypc_server_restore.sh>>>
#!/bin/bash
# Runs ON the server being overwritten (Production = DRServer2, or Staging = 10.199).
#   bash oxypc_server_restore.sh <bundle.tgz> <production|staging>
# Replaces that server's data AND attachments with the bundle made by SYNC_DATABASES.bat.
#   1. backs up the server's current data + attachments to ~/oxypc_<role>_before_<time>.*
#   2. stops the app, recreates an empty database, loads the copy
#   3. starts the app and replaces attachments (uploads, stress reports, payment proofs)
#   4. Staging only: switches webhooks off (Staging must never send to real systems)
#   5. checks the app is healthy and prints record counts
# Works whether the database runs in the oxypc-db container or as the server's own PostgreSQL.
set -e
BUNDLE="$1"
ROLE="$2"
STAMP="$(date +%Y%m%d_%H%M)"
WORK="$HOME/oxypc_sync_work"
[ -f "$BUNDLE" ] || { echo "STOPPED: $BUNDLE not found."; exit 1; }
[ "$ROLE" = "production" ] || [ "$ROLE" = "staging" ] || { echo "STOPPED: say production or staging."; exit 1; }

sudo rm -rf "$WORK"; mkdir -p "$WORK"
tar xzf "$BUNDLE" -C "$WORK"
[ "$(head -c 5 "$WORK/db.dump")" = "PGDMP" ] || { echo "STOPPED: no database copy inside $BUNDLE."; exit 1; }

if sudo docker ps -a --format '{{.Names}}' | grep -qx oxypc-db; then
  IN_DOCKER=1
  q()       { sudo docker exec oxypc-db psql -U oxypc_user -d "$1" -q -tA -c "$2"; }
  dump()    { sudo docker exec oxypc-db pg_dump -U oxypc_user -d oxypc_db -Fc; }
  restore() { sudo docker exec -i oxypc-db pg_restore -U oxypc_user -d oxypc_db --no-owner --no-acl --role=oxypc_user; }
  OWNER=oxypc_user
else
  IN_DOCKER=""
  q()       { sudo -u postgres psql -d "$1" -q -tA -c "$2"; }
  dump()    { sudo -u postgres pg_dump -d oxypc_db -Fc; }
  OWNER="$(q postgres "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname='oxypc_db'")"
  [ -n "$OWNER" ] || OWNER=postgres
  restore() { sudo -u postgres pg_restore -d oxypc_db --no-owner --no-acl --role="$OWNER"; }
fi

echo "==> 1/5  Backing up this server's current data and attachments"
dump > ~/oxypc_${ROLE}_before_$STAMP.dump
mkdir -p "$WORK/old/static"
for p in uploads static/stress_reports private_uploads; do
  sudo docker cp oxypc-app:/app/$p "$WORK/old/$p" 2>/dev/null || true
done
sudo tar czf ~/oxypc_${ROLE}_before_$STAMP.files.tgz -C "$WORK/old" . 2>/dev/null || true
echo "    saved ~/oxypc_${ROLE}_before_$STAMP.dump and .files.tgz"

echo "==> 2/5  Loading the database copy (a minute or two - the app is offline meanwhile)"
sudo docker stop oxypc-app >/dev/null
q postgres "DROP DATABASE IF EXISTS oxypc_db WITH (FORCE);"
q postgres "CREATE DATABASE oxypc_db OWNER \"$OWNER\";"
restore < "$WORK/db.dump" 2>&1 | grep -i "error" | head -15 || true

echo "==> 3/5  Starting the app and replacing attachments"
sudo docker start oxypc-app >/dev/null
for p in uploads static/stress_reports private_uploads; do
  sudo docker exec -u 0 oxypc-app sh -c "mkdir -p /app/$p && find /app/$p -mindepth 1 -not -name .gitkeep -delete"
  if [ -d "$WORK/files/$p" ]; then
    sudo docker cp "$WORK/files/$p/." oxypc-app:/app/$p/
  fi
  sudo docker exec -u 0 oxypc-app chown -R 1000:1000 /app/$p
  n=$(sudo docker exec oxypc-app sh -c "find /app/$p -type f | wc -l")
  printf "    %-22s %s files\n" "$p" "$n"
done

if [ "$ROLE" = "staging" ]; then
  echo "==> 4/5  Switching webhooks off in Staging"
  q oxypc_db "DO \$\$ BEGIN IF to_regclass('public.webhooks') IS NOT NULL THEN UPDATE webhooks SET is_active = false; END IF; END \$\$;"
else
  echo "==> 4/5  Production: webhooks left as they are in the copy (check Settings > Webhooks)"
fi

echo "==> 5/5  Checking"
sudo docker restart oxypc-app >/dev/null
OK=""
for i in $(seq 1 40); do
  for port in 8003 8000 8001 80; do
    if curl -sf "http://localhost:$port/health" >/dev/null; then OK=1; break 2; fi
  done
  sleep 3
done
for t in users lots devices sales; do
  n=$(q oxypc_db "SELECT count(*) FROM $t" 2>/dev/null || echo n/a)
  printf "    %-8s %s\n" "$t" "$n"
done
sudo rm -rf "$WORK" "$BUNDLE"
if [ -n "$OK" ]; then
  echo "DONE. ${ROLE^} has the copied data and attachments."
else
  echo "WARNING: the app did not answer in 2 minutes. Check: sudo docker logs --tail 50 oxypc-app"
  exit 1
fi
<<<OXY-END>>>
<<<OXY-FILE oxypc-docker-install.sh>>>
#!/bin/bash
# =============================================================================
#  OxyPC Inventory - Docker install / reinstall script (Ubuntu 22.04 / 24.04)
#  Made 2026-11-25 from the DRServer2 Staging setup (http://172.16.20.28:8002).
#
#  WHAT IT DOES
#    1. Installs Docker if it is missing (skips if already installed)
#    2. Downloads the app code from GitHub into /opt/oxypc (asks for your
#       GitHub username + token the first time)
#    3. Starts a private PostgreSQL 17 database container (oxypc-db)
#    4. Writes /opt/oxypc/.env with a random database password + secret keys
#    5. Optionally loads data from a backup file (pg_dump -Fc) and switches
#       webhooks off, so a copy never sends messages to real systems
#    6. Builds and starts the app container (oxypc-app) on the chosen port
#    7. Optionally sets up auto-update: every 2 minutes it checks GitHub and
#       rebuilds when the branch has new code (rolls back if it fails)
#
#  It only creates/changes things named oxypc-*. Other containers on the
#  server are never touched.
#
#  HOW TO USE (on the server, as a user with sudo):
#    1. Copy this file to the server, e.g. from your PC:
#         scp oxypc-docker-install.sh ciuser@<server-ip>:~/
#    2. On the server:
#         chmod +x ~/oxypc-docker-install.sh
#         ~/oxypc-docker-install.sh
#    Optional settings (put in front of the command):
#         PORT=8002            port people open in the browser (default 8002)
#         BRANCH=staging       GitHub branch: staging or main (default staging)
#         DUMP=~/backup.dump   load this backup instead of starting empty
#         AUTODEPLOY=yes       set up the 2-minute auto-update (default yes)
#    Example - fresh copy of production data on port 8002:
#         DUMP=~/oxypc_prod_2026-11-25.dump ~/oxypc-docker-install.sh
#
#  AFTER INSTALL
#    Open:        http://<server-ip>:<PORT>
#    Logs:        sudo docker logs -f oxypc-app
#    Update now:  sudo systemctl start oxypc-testing-deploy.service
#    Auto-update log: sudo journalctl -u oxypc-testing-deploy --no-pager | tail
# =============================================================================
set -e

PORT="${PORT:-8002}"
BRANCH="${BRANCH:-staging}"
DUMP="${DUMP:-}"
AUTODEPLOY="${AUTODEPLOY:-yes}"
REPO="https://github.com/Bluemonk123/oxypc-inventory.git"
APP_DIR="/opt/oxypc"
NET="oxypc-net"
DB_VOLUME="oxypc_pgdata"

say() { echo; echo "==> $*"; }

# --- 1. Docker --------------------------------------------------------------
if ! command -v docker >/dev/null 2>&1; then
  say "Installing Docker"
  sudo apt-get update
  sudo apt-get install -y ca-certificates curl git
  sudo install -m 0755 -d /etc/apt/keyrings
  sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  sudo chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
    | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
  sudo apt-get update
  sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
else
  say "Docker already installed: $(docker --version)"
fi
command -v git >/dev/null 2>&1 || sudo apt-get install -y git

# Stop if an OxyPC install already exists (never overwrite by accident)
if sudo docker ps -a --format '{{.Names}}' | grep -qx 'oxypc-app\|oxypc-db'; then
  echo
  echo "STOP: containers named oxypc-app / oxypc-db already exist on this server."
  echo "Back up and rename or remove them first, for example:"
  echo "  sudo docker exec oxypc-db pg_dump -U oxypc_user -d oxypc_db -Fc > ~/oxypc_before_reinstall.dump"
  echo "  sudo docker stop oxypc-app oxypc-db"
  echo "  sudo docker rename oxypc-app oxypc-app-old; sudo docker rename oxypc-db oxypc-db-old"
  exit 1
fi
if sudo ss -ltn | grep -q ":${PORT}\b"; then
  echo "STOP: port ${PORT} is already in use on this server. Run again with PORT=<free port>."
  exit 1
fi

# --- 2. Code ----------------------------------------------------------------
say "Downloading code ($BRANCH) into $APP_DIR"
sudo mkdir -p "$APP_DIR" && sudo chown "$(id -u):$(id -g)" "$APP_DIR"
if [ -d "$APP_DIR/.git" ]; then
  git -C "$APP_DIR" fetch origin "$BRANCH" && git -C "$APP_DIR" checkout -q "$BRANCH" && git -C "$APP_DIR" reset -q --hard "origin/$BRANCH"
else
  git clone -b "$BRANCH" "$REPO" "$APP_DIR"
fi
cd "$APP_DIR"
echo "Code version: $(git log --oneline -1)"

# --- 3. Database ------------------------------------------------------------
say "Starting the database container (oxypc-db)"
sudo docker network inspect "$NET" >/dev/null 2>&1 || sudo docker network create "$NET" >/dev/null
DBPW="$(openssl rand -hex 16)"
sudo docker run -d --name oxypc-db --network "$NET" --restart unless-stopped \
  -e POSTGRES_USER=oxypc_user -e POSTGRES_PASSWORD="$DBPW" -e POSTGRES_DB=oxypc_db \
  -v "$DB_VOLUME":/var/lib/postgresql/data postgres:17-alpine >/dev/null
until sudo docker exec oxypc-db pg_isready -U oxypc_user >/dev/null 2>&1; do sleep 2; done
sleep 3

# --- 4. Settings file -------------------------------------------------------
say "Writing $APP_DIR/.env"
cat > .env <<EOF
OXYPC_DATABASE_URL=postgresql+asyncpg://oxypc_user:${DBPW}@oxypc-db:5432/oxypc_db
OXYPC_SECRET_KEY=$(openssl rand -hex 32)
OXYPC_API_KEY=$(openssl rand -hex 24)
OXYPC_PORT=${PORT}
OXYPC_HOST=0.0.0.0
EOF
chmod 600 .env
mkdir -p uploads backups static/stress_reports
sudo chown -R 1000:1000 uploads backups static/stress_reports

# --- 5. Data ----------------------------------------------------------------
if [ -n "$DUMP" ]; then
  say "Loading data from $DUMP"
  sudo docker exec -i oxypc-db pg_restore -U oxypc_user -d oxypc_db --no-owner --role=oxypc_user < "$DUMP" || true
  sudo docker exec oxypc-db psql -U oxypc_user -d oxypc_db -c "UPDATE webhooks SET is_active = false;" || true
fi

# --- 6. App -----------------------------------------------------------------
say "Building the app image (takes a few minutes the first time)"
sudo docker build -q -t oxypc-app-new .
say "Starting the app container (oxypc-app) on port $PORT"
sudo docker run -d --name oxypc-app --network "$NET" --restart unless-stopped -p "${PORT}:${PORT}" --env-file "$APP_DIR/.env" \
  -v "$APP_DIR/uploads:/app/uploads" -v "$APP_DIR/backups:/app/backups" -v "$APP_DIR/static/stress_reports:/app/static/stress_reports" \
  --health-cmd "python -c \"import urllib.request;urllib.request.urlopen('http://localhost:${PORT}/health',timeout=3)\"" \
  oxypc-app-new uvicorn main:app --host 0.0.0.0 --port "$PORT" --workers 1 --proxy-headers >/dev/null
for i in $(seq 1 30); do curl -sf "http://localhost:${PORT}/health" >/dev/null && break; sleep 3; done
curl -s "http://localhost:${PORT}/health"; echo

if [ -z "$DUMP" ]; then
  say "Empty database: create the first admin login"
  echo "(Type the admin password at the hidden 'Password' prompt - pressing Enter uses the well-known default.)"
  sudo docker exec -it oxypc-app python setup_db.py
fi

# --- 7. Auto-update ---------------------------------------------------------
if [ "$AUTODEPLOY" = "yes" ]; then
  say "Setting up auto-update from GitHub branch '$BRANCH' (every 2 minutes)"
  sudo git config --global --add safe.directory "$APP_DIR"
  sudo git -C "$APP_DIR" config credential.helper store
  echo "Enter your GitHub username + token once more so the server can update on its own:"
  sudo git -C "$APP_DIR" pull -q origin "$BRANCH" || true
  sudo tee /usr/local/bin/oxypc-testing-deploy.sh >/dev/null <<EOF
#!/bin/bash
# OxyPC auto-deploy: rebuild when GitHub '$BRANCH' has new commits; roll back on failure.
set -e
cd $APP_DIR
git fetch -q origin $BRANCH
[ "\$(git rev-parse HEAD)" = "\$(git rev-parse origin/$BRANCH)" ] && exit 0
echo "\$(date) deploying \$(git rev-parse --short origin/$BRANCH)"
git reset -q --hard origin/$BRANCH
docker tag oxypc-app-new oxypc-app-prev 2>/dev/null || true
docker build -q -t oxypc-app-new .
run() {
  docker rm -f oxypc-app >/dev/null 2>&1 || true
  docker run -d --name oxypc-app --network $NET --restart unless-stopped -p $PORT:$PORT --env-file $APP_DIR/.env \\
    -v $APP_DIR/uploads:/app/uploads -v $APP_DIR/backups:/app/backups -v $APP_DIR/static/stress_reports:/app/static/stress_reports \\
    --health-cmd "python -c \\"import urllib.request;urllib.request.urlopen('http://localhost:$PORT/health',timeout=3)\\"" \\
    "\$1" uvicorn main:app --host 0.0.0.0 --port $PORT --workers 1 --proxy-headers >/dev/null
}
run oxypc-app-new
for i in \$(seq 1 30); do curl -sf http://localhost:$PORT/health >/dev/null && { echo "\$(date) OK"; exit 0; }; sleep 3; done
echo "\$(date) new version failed health check - rolling back"; run oxypc-app-prev; exit 1
EOF
  sudo chmod +x /usr/local/bin/oxypc-testing-deploy.sh
  sudo tee /etc/systemd/system/oxypc-testing-deploy.service >/dev/null <<'EOF'
[Unit]
Description=OxyPC auto-deploy
[Service]
Type=oneshot
Environment=HOME=/root
ExecStart=/usr/local/bin/oxypc-testing-deploy.sh
EOF
  sudo tee /etc/systemd/system/oxypc-testing-deploy.timer >/dev/null <<'EOF'
[Unit]
Description=Check GitHub for new OxyPC code every 2 minutes
[Timer]
OnBootSec=2min
OnUnitActiveSec=2min
[Install]
WantedBy=timers.target
EOF
  sudo systemctl daemon-reload
  sudo systemctl enable --now oxypc-testing-deploy.timer
fi

say "DONE"
IP="$(hostname -I | awk '{print $1}')"
echo "Open:  http://${IP}:${PORT}   (or the server's office address)"
echo "Logs:  sudo docker logs -f oxypc-app"
<<<OXY-END>>>
