#!/bin/bash
# Builds the Device Care Agent installer for macOS (2026-12-13). Run ON A MAC:
#     bash packaging/build_mac.sh
# Result: dist/DeviceCareAgent-mac.pkg
# Needs: Python 3.10 - 3.12 (python.org) and Apple's command line tools (xcode-select --install).
# Which Macs it runs on: the build matches the Mac it is built on. Built on an Intel Mac it
# also runs on Apple-chip Macs through Rosetta; built on an Apple-chip Mac it does NOT run on Intel Macs.
set -e
cd "$(dirname "$0")/.."
if [ "$(uname)" != "Darwin" ]; then echo "This must be run on a Mac."; exit 1; fi
command -v python3 >/dev/null || { echo "Python 3 was not found. Install it from python.org."; exit 1; }
command -v pkgbuild >/dev/null || { echo "Apple's command line tools are missing. Run: xcode-select --install"; exit 1; }

echo "=== 1/5  Preparing a private build folder (build_env) ==="
[ -d build_env ] || python3 -m venv build_env
source build_env/bin/activate
pip install --upgrade pip >/dev/null
pip install -r requirements.txt "pyinstaller>=6,<7"

echo "=== 2/5  App icon ==="
rm -rf build/icon.iconset && mkdir -p build/icon.iconset
for s in 16 32 128 256; do
  sips -z $s $s assets/app_icon.png --out build/icon.iconset/icon_${s}x${s}.png >/dev/null
  sips -z $((s*2)) $((s*2)) assets/app_icon.png --out build/icon.iconset/icon_${s}x${s}@2x.png >/dev/null
done
iconutil -c icns build/icon.iconset -o build/app_icon.icns

echo "=== 3/5  Background service ==="
pyinstaller --noconfirm --clean --onefile --name DeviceCareAgentService --paths . agent/daemon.py

echo "=== 4/5  Menu bar app ==="
pyinstaller --noconfirm --clean --windowed --name "Device Care Agent" --paths . \
  --add-data "assets:assets" --icon build/app_icon.icns \
  --osx-bundle-identifier com.devicecare.menubar agent/menubar.py
/usr/libexec/PlistBuddy -c "Add :LSUIElement bool true" "dist/Device Care Agent.app/Contents/Info.plist" 2>/dev/null || \
/usr/libexec/PlistBuddy -c "Set :LSUIElement true" "dist/Device Care Agent.app/Contents/Info.plist"

echo "=== 5/5  Installer package ==="
rm -rf pkgroot
mkdir -p pkgroot/Applications pkgroot/Library/DeviceCareAgent pkgroot/Library/LaunchDaemons pkgroot/Library/LaunchAgents
cp -R "dist/Device Care Agent.app" pkgroot/Applications/
cp dist/DeviceCareAgentService packaging/uninstall.sh pkgroot/Library/DeviceCareAgent/
cp packaging/com.devicecare.agent.plist pkgroot/Library/LaunchDaemons/
cp packaging/com.devicecare.menubar.plist pkgroot/Library/LaunchAgents/
chmod 755 packaging/scripts/preinstall packaging/scripts/postinstall pkgroot/Library/DeviceCareAgent/uninstall.sh
pkgbuild --root pkgroot --identifier com.devicecare.agent --version 1.0.0 \
  --scripts packaging/scripts --install-location / dist/DeviceCareAgent-mac.pkg

echo
echo "Done. The installer is: dist/DeviceCareAgent-mac.pkg"
