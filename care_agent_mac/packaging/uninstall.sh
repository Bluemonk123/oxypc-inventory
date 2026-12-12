#!/bin/bash
# Removes Device Care Agent from this Mac completely:
#   sudo /Library/DeviceCareAgent/uninstall.sh
if [ "$(id -u)" != "0" ]; then echo "Run with sudo:  sudo $0"; exit 1; fi
/bin/launchctl bootout system/com.devicecare.agent 2>/dev/null || true
for uid in $(/usr/bin/dscl . -list /Users UniqueID | /usr/bin/awk '$2 >= 500 {print $2}'); do
  /bin/launchctl bootout "gui/$uid/com.devicecare.menubar" 2>/dev/null || true
done
/usr/bin/pkill -f "Device Care Agent.app" 2>/dev/null || true
/bin/rm -f /Library/LaunchDaemons/com.devicecare.agent.plist /Library/LaunchAgents/com.devicecare.menubar.plist /var/run/devicecareagent.sock
/bin/rm -rf "/Applications/Device Care Agent.app" "/Library/Application Support/DeviceCareAgent" /Library/DeviceCareAgent
/usr/sbin/pkgutil --forget com.devicecare.agent >/dev/null 2>&1 || true
echo "Device Care Agent has been removed."
