# Device Care Agent — Windows service + tray

A support program for a sold laptop: warranty status, "Get support" tickets with an
optional health check the customer agrees to, my tickets and offers. The name is neutral
(no company name) and no server address is built in, so **one build works for every
company**: the installer asks for the server address and a one-time pairing code.

## Build the installer (on a Windows PC)

1. Install Python 3.10 - 3.12 (python.org, tick "Add python.exe to PATH").
2. Install Inno Setup 6 (jrsoftware.org) — it makes the Setup file.
3. Double-click `packaging\build.bat`.

Result: `dist\DeviceCareAgentSetup.exe`.

To give it to the team: copy that file into the application's `downloads` folder and
deploy. It then appears under Customer Care -> Provision Device with a Download button.
The macOS version is a separate program in `care_agent_mac` (built on a Mac).

## Install on a laptop

Run `DeviceCareAgentSetup.exe` as administrator. Enter the server address
(https://...) and the one-time code from Customer Care -> Provision Device.
It installs to Program Files, registers and starts the service, connects the laptop,
and shows the tray icon at every sign-in.

Silent, for imaging:
`DeviceCareAgentSetup.exe /VERYSILENT /SUPPRESSMSGBOXES /server=https://your.server /code=ONE-TIME-CODE`

Uninstall: Windows Settings -> Apps -> Device Care Agent. This stops and removes the
service and deletes the stored device identity, server address and waiting tickets
(`%PROGRAMDATA%\DeviceCareAgent`).

## Where things are kept on the laptop

- Programs: `Program Files\Device Care Agent\CareAgentService.exe`, `CareAgentTray.exe`
- Data: `%PROGRAMDATA%\DeviceCareAgent` (config.json = server address; credential and queue are encrypted to that machine)
- Service name / named pipe: `DeviceCareAgent`
- Tray icon: `assets\app_icon.png` (replace the file and rebuild to change it)

## Layout

```
common/
  ipc_protocol.py        Named-pipe framing + command allowlist (both sides import this)
  diagnostics_schema.py   Field registry, mirrors services/care_service.py's allowlist
service/
  care_agent_service.py   Windows service entry point (win32serviceutil)
  api_client.py           /care/api/v1 HTTP client, envelope + idempotency handling
  credential_store.py     Machine-bound DPAPI storage for the device token
  offline_queue.py         Encrypted local queue, retry/backoff, dead-letter
  diagnostics_collector.py WMI/Event Log collectors, allowlist-only output
  ipc_server.py            Named-pipe server, dispatch table == the allowlist
tray/
  tray_app.py              pystray tray icon + menu (warranty, get support, tickets, offers)
  ipc_client.py            Named-pipe client — the tray's ONLY channel to the service
```

## What this pass delivers

- The full local IPC contract (spec 8.3), enforced identically on both ends
  via a shared allowlist — not just documented, structurally impossible to
  bypass without editing `common/ipc_protocol.py` on both sides.
- Machine-bound DPAPI credential storage (spec 8.4/11.2) — the tray process
  never has code that can read the credential file at all.
- An offline queue with the spec's exact defaults (7-day retention, 10
  pending tickets, 10 pending diagnostics, exponential backoff + jitter,
  dead-letter after repeated failure).
- A diagnostics collector that can only ever return fields present in
  `common/diagnostics_schema.DIAGNOSTIC_FIELD_REGISTRY` — there is no code
  path that forwards an arbitrary WMI/Event Log value to the server.
- An API client matching the section 12 envelope/error contract, including
  idempotency keys on ticket submission.
- A tray app that shows the diagnostic disclosure and requires explicit
  consent before running diagnostics, per spec section 4.3 / 17.4.

## Not done yet — do not give to real customers without these

1. **Code signing: decided against for now (2026-12-13, owner's decision).** The
   company does not want its name shown to customers, and a certificate carries a
   legal company name. Effect: Windows shows "unknown publisher" when the team installs
   it (More info -> Run anyway), and unsigned programs are more likely to be flagged by
   antivirus. Test with Windows Defender on before giving it to customers.
2. **Update method** (signed manifest, staged rollout, kill switch). Not built: a
   problem on laptops already sold could only be fixed by reinstalling.
3. **Testing on real Windows PCs.** The 2026-12-13 packaging (build.bat, installer.iss,
   the `pair` command, running as a packaged service) was written on a non-Windows
   machine and has NOT been run yet. Build it, install on a test laptop, pair, raise a
   ticket, uninstall — before anything else.
4. **Real hardware validation** of the health checks across the models actually sold.
5. **Automatic install during imaging** (generate and redeem the pairing code without typing).

## Developer run without the installer (as administrator)

```
pip install -r requirements.txt
python service\care_agent_service.py pair <one-time code> --server https://your.server
python service\care_agent_service.py --startup auto install
python service\care_agent_service.py start
python tray\tray_app.py
```
