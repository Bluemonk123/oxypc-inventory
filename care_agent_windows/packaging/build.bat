@echo off
rem Builds the Device Care Agent on a Windows PC (2026-12-13).
rem   1. CareAgentService.exe and CareAgentTray.exe  -> dist\
rem   2. DeviceCareAgentSetup.exe (the installer)    -> dist\   (needs Inno Setup 6)
rem Needs: Python 3.10 - 3.12 from python.org, and an internet connection the first time.
setlocal
cd /d "%~dp0.."

where python >nul 2>nul
if errorlevel 1 (
  echo Python was not found. Install Python 3.12 from python.org, tick "Add python.exe to PATH", then run this again.
  pause & exit /b 1
)

echo === 1/4  Preparing a private build folder (build_env) ===
if not exist build_env python -m venv build_env
call build_env\Scripts\activate.bat
python -m pip install --upgrade pip >nul
pip install -r requirements.txt "pyinstaller>=6,<7"
if errorlevel 1 ( echo Could not install the build tools. See the message above. & pause & exit /b 1 )

echo === 2/4  Building CareAgentService.exe ===
pyinstaller --noconfirm --clean --onefile --name CareAgentService --paths . ^
  --hidden-import win32timezone --hidden-import servicemanager ^
  --icon packaging\app_icon.ico service\care_agent_service.py
if errorlevel 1 ( echo The service build failed. & pause & exit /b 1 )

echo === 3/4  Building CareAgentTray.exe ===
pyinstaller --noconfirm --clean --onefile --noconsole --name CareAgentTray --paths . ^
  --add-data "assets;assets" --hidden-import pystray._win32 ^
  --icon packaging\app_icon.ico tray\tray_app.py
if errorlevel 1 ( echo The tray build failed. & pause & exit /b 1 )

echo === 4/4  Building the installer ===
set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%ISCC%" (
  "%ISCC%" packaging\installer.iss
  if errorlevel 1 ( echo The installer build failed. & pause & exit /b 1 )
  echo.
  echo Done. The installer is: dist\DeviceCareAgentSetup.exe
) else (
  echo.
  echo The two programs are in dist\ but the installer was NOT made:
  echo Inno Setup 6 is not installed. Install it from jrsoftware.org and run this file again.
)
echo.
pause
