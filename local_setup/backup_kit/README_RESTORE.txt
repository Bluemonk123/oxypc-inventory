OxyPC STAGING backup - how to restore
=====================================
This zip holds everything for staging: the database (database.sql), the uploaded
files (uploads), the app code (code) and these restore files.

ON WINDOWS
  1. Copy the zip to the PC and unzip it (right-click > Extract All).
  2. Open the unzipped folder and double-click RESTORE_ON_WINDOWS.bat
  3. Type YES. Staging is restored to Documents\OxyPC-Staging and starts at
     http://localhost:8001

ON MAC
  1. Copy the zip to the Mac and double-click it to unzip.
  2. Open the unzipped folder and double-click RESTORE_ON_MAC.command
     (if macOS says it can't be opened: right-click it > Open > Open, or in
      Terminal type  bash  and a space, drag the file in, press Enter)
  3. Type YES. Staging is restored to ~/Documents/OxyPC-Staging and starts at
     http://localhost:8001 (keep that Terminal window open).
     Next time start it with ~/Documents/OxyPC-Staging/START_STAGING.command

UPDATE THE CODE ON THE MAC FROM GITHUB (no new backup needed)
  Double-click UPDATE_CODE_FROM_GITHUB.command and press Enter for the
  'staging' branch (or type main). It replaces only the code with the latest
  from GitHub; the database, uploads, .env and config.ini stay as they are.
  First time GitHub asks you to sign in (username + Personal Access Token).

LOAD THE LATEST PRODUCTION DATA ON THE MAC (no new backup zip needed)
  On production: Admin > Users > Backups > download the newest
  oxypc_YYYYMMDD_HHMMSS.sql.gz. Then double-click LOAD_PRODUCTION_BACKUP.command
  and type YES. It takes the newest oxypc_*.sql.gz from Downloads and replaces
  the staging database. Sign in with your PRODUCTION username and password.

NEEDS ON A NEW MACHINE
  PostgreSQL and Python 3.11+ must be installed first - the restore tells you
  the exact install command if either is missing. Internet is needed the first
  time (Python packages).

WHAT RESTORE DOES
  Replaces the STAGING code, database and uploads on that machine with the
  ones in this backup. Production is never touched. Outbound webhooks are
  switched off in the restored staging copy. Sign in with the same
  username/password as on the machine the backup was taken from.
