---
name: local-setup
description: Use when the user wants OxyPC running on a new or existing Windows PC or Mac (local staging), asks about the OxyPC_Staging.bat / OxyPC_Staging.command launcher, or wants to change it.
---

# Local setup package (OxyPC staging on Windows / Mac)

Everything for a local staging copy is in `local_setup/` (read `local_setup/README.md` first).

## Setting up a computer for the user
1. Point them to the launcher for their OS:
   - Windows: `local_setup/windows/OxyPC_Staging.bat` -> save into `Documents\OxyPC-Staging\`, double-click.
   - Mac: `local_setup/mac/OxyPC_Staging.command` -> double-click (first time right-click > Open > Open).
2. Menu `9` -> `1` installs Git / Python 3.12 / PostgreSQL / Node.js (asks first).
3. Menu `9` -> Fresh install from GitHub (empty DB; they type the first admin password themselves),
   or `9` -> Set up from a backup zip.
4. Menu `1` starts it at http://localhost:8001. Menu `2` copies production data (they type the
   server password; never ask for it, never store it).

If you have a shell on their computer (device_bash), you may run the same steps, but every
password (admin, server, GitHub) is typed by the user, never by you.

## After copying changes onto the user's computer
Always write one line to `Documents/OxyPC-Staging/last_claude_sync.txt` (outside app/, so git's
"held test changes" check ignores it), e.g. `14 Dec 2026, 4:40 pm IST - 23 files (telecaller delete, table headers)`.
The launcher menu shows it as "Last synced from Claude".

## Changing the launchers
- Edit only the sources: `local_setup/windows/src/` (menu.bat + *.ps1), `local_setup/mac/src/launcher.sh`,
  `local_setup/server/*.sh`, `local_setup/backup_kit/`.
- Rebuild: `python local_setup/build_launchers.py` (fails on non-ASCII or a line starting with `:`).
- Check: `bash -n local_setup/mac/OxyPC_Staging.command`; for the .bat, simulate the extraction regex
  and confirm every `goto`/`call` label exists.
- Keep both launchers' menu numbers the same. Commit the built files with the sources
  (normal commit-deploy-gate rules apply).

## Facts the scripts rely on
- Folder `Documents/OxyPC-Staging`: `app/` (git checkout), `pgdata/` (PostgreSQL, port 5433),
  `staging_db_superuser_password.txt`, Windows also `staging_paths.bat`.
- Staging DB/user `oxypc_staging`; app on port 8001 with `--reload`.
- Production = DRServer2 `ciuser@172.16.20.28` (app.oxypc.com, git branch `staging`);
  staging server = `root@10.199.206.109` (app.oxypc.org, branch `main`).
- Copies into any staging switch outbound webhooks off.
