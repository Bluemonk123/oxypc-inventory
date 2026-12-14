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
powershell -NoProfile -ExecutionPolicy Bypass -Command "$t=[IO.File]::ReadAllText($env:OXY_SELF); $n=0; foreach($m in [regex]::Matches($t,'(?ms)^<<<OXY-FILE (\S+)>>>\r?\n(.*?)^<<<OXY-END>>>')){ $name=$m.Groups[1].Value; $c=$m.Groups[2].Value; if($name -like '*.sh'){ $c=$c.Replace([string][char]13,'') }; [IO.File]::WriteAllText((Join-Path $env:OXY_TMP $name),$c); $n++ }; if($n -lt __NFILES__){ exit 1 }"
exit /b %errorlevel%

:: ===========================================================================
::  Everything below is never run by Windows directly. These are the helper
::  scripts, unpacked to %TEMP%\oxypc_launcher each time this file starts.
:: ===========================================================================
