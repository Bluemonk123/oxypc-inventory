# OxyPC local setup package (Windows + Mac)

One file per computer runs everything for a local **staging** copy of OxyPC:
start/stop, update code, copy production data, backups, auto-start and
one-time setup (programs, fresh install, new machine from a backup, Linux server).

| Computer | File | How to open |
|---|---|---|
| Windows | `windows/OxyPC_Staging.bat` | double-click |
| Mac | `mac/OxyPC_Staging.command` | double-click (first time: right-click > Open > Open) |

Staging lives in `Documents/OxyPC-Staging` on both (`app/` = this repo,
`pgdata/` = its own PostgreSQL on port **5433**, app on **http://localhost:8001**).
Production and the staging server are only changed by options that ask you
to type `YES` / `OVERWRITE PRODUCTION`.

## Brand-new computer
1. Get the launcher: download it from GitHub (this folder), or copy it from another machine.
   - Windows: put it in `Documents\OxyPC-Staging\`. Started from inside a code checkout,
     it copies itself there and opens that copy.
   - Mac: anywhere; it always uses `~/Documents/OxyPC-Staging`.
2. `9` One-time setup > `1` Install missing programs (Git, Python 3.12, PostgreSQL, Node.js).
3. Then either
   - `9` > **Fresh install from GitHub**: empty database, you choose the first admin login; or
   - `9` > **Set up from a backup zip** (`OxyPC_Staging_Backup_<date>.zip` made by option 5).
4. `1` Start staging. `2` copies today's production data in (needs ssh to DRServer2).

## Menu (same numbers on both)
| Key | What |
|---|---|
| 1 | Start DB + app with the code as it is on this computer (Claude copies changes here; GitHub only on push) |
| U | Get the latest code from GitHub (keeps local changes that are not on GitHub yet) |
| 2 | Copy live data Production (DRServer2, app.oxypc.com) -> this computer: database + attachments |
| 3 | Stop app + database |
| 4 | Open http://localhost:8001 |
| 5 | Back up staging to one zip (database + uploads + code + restore files) |
| 6 | Load a downloaded production backup `oxypc_*.sql.gz` (Admin > Users > Backups) |
| 7 | Copy data between Production / Staging server (app.oxypc.org) / this computer |
| 8 | Auto-start at sign-in on/off |
| 9 | One-time setup (see above; Windows also: firewall port 8001, reset PostgreSQL password) |
| C | Claude Code on FreeLLMAPI free tokens |

## "Last synced from Claude"
When Claude copies its changes onto a computer it also writes one line to
`Documents/OxyPC-Staging/last_claude_sync.txt` (time + what was synced). The menu shows it.

## Files that stay on each computer (never in git)
`app/.env` (database password, secret key), `staging_paths.bat` (Windows),
`staging_db_superuser_password.txt`, `pgdata/`, `OxyPC-Staging-Backups/`.

## Changing the launchers
Edit the sources, then rebuild both single files:

```
python local_setup/build_launchers.py
```

- `windows/src/menu.bat` (menu, batch) + `windows/src/*.ps1` (helpers, embedded and
  unpacked to `%TEMP%\oxypc_launcher` at run time)
- `mac/src/launcher.sh`
- `server/*.sh` (run on the Linux servers; embedded in both launchers)
- `backup_kit/` (restore files that go inside every backup zip)

Rules: ASCII only; no line in an embedded file may start with `:`; `.bat`/`.ps1` are
CRLF and `.command`/`.sh` LF (see `.gitattributes`). Commit the rebuilt files too.
