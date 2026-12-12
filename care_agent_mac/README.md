# Device Care Agent — macOS

The Mac version of the support program for a sold laptop: a menu bar icon with
warranty status, "Get support" tickets (with an optional health check the customer
agrees to and reviews), my tickets and offers. Neutral name, no company name, no
server address built in.

## Status (2026-12-13)

Written but **never run on a Mac**. The background service's logic (connecting,
tickets, offline queue, permissions on the stored files) was tested on another
system against a stand-in server. The parts that need a real Mac were not: the
menu bar app, the dialogs, the health check readings, the build and the installer.
Expect fixes on the first build.

## Build the installer (on a Mac)

1. Install Python 3.10 - 3.12 from python.org and Apple's command line tools
   (`xcode-select --install`).
2. In Terminal, from this folder: `bash packaging/build_mac.sh`

Result: `dist/DeviceCareAgent-mac.pkg`.

Which Macs it runs on: the build matches the Mac it was built on. Built on an Intel
Mac it also runs on Apple-chip Macs through Rosetta. Built on an Apple-chip Mac it
does not run on Intel Macs. For a refurbished range that includes Intel MacBooks,
build on an Intel Mac.

To give it to the team: copy the .pkg into the application's `downloads` folder and
deploy. It then appears under Customer Care -> Provision Device with a Download button.

## Install on a Mac

1. Double-click the .pkg. It is not signed, so macOS blocks it the first time:
   right-click the file -> Open, or System Settings -> Privacy & Security -> Open Anyway.
2. The icon appears in the menu bar. Choose **Connect this Mac…** and enter the server
   address (https://…) and the one-time code from Customer Care -> Provision Device.

From Terminal instead (for example during imaging):

```
sudo installer -pkg DeviceCareAgent-mac.pkg -target /
sudo /Library/DeviceCareAgent/DeviceCareAgentService pair ONE-TIME-CODE --server https://your.server
```

Uninstall: `sudo /Library/DeviceCareAgent/uninstall.sh`

## Where things are kept on the Mac

- Menu bar app: `/Applications/Device Care Agent.app` (starts at sign-in: `/Library/LaunchAgents/com.devicecare.menubar.plist`)
- Background service: `/Library/DeviceCareAgent/DeviceCareAgentService` (`/Library/LaunchDaemons/com.devicecare.agent.plist`, runs as root)
- Data, readable by root only: `/Library/Application Support/DeviceCareAgent` (server address, device identity, waiting tickets, log)

## Differences from the Windows agent

- The device identity is protected by file permissions (root only), not by Windows' machine-bound encryption.
- The health check reads make, model, processor, memory, macOS version, storage, disk health, battery health and charge cycles. It does not read system warning logs.
- Connecting is done from the menu ("Connect this Mac…") or the `pair` command, because a Mac installer cannot ask questions.

## Not done

Code signing and notarisation (decided against for now: no company name is to be
shown), an update method, and testing across the Mac models actually sold.
