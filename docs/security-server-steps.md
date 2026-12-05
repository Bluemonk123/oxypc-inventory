# Security — server steps, one by one (Data Security Checklist, 2026-12-05)

For the person who looks after the servers. Do it **once on production
(app.oxypc.com)** and **once on staging (app.oxypc.org)**.

**Before you start:** the code must be pushed first, so the files used below are
on the server. Do this after office hours: step 2 logs everyone out once.

**How to read this:**
- A grey box is **what you type**. Type or paste it and press **Enter**.
- Words in `<angle brackets>` are placeholders. Replace them, without the brackets.
- If anything prints an error, stop and send Claude a screenshot. **Never send
  passwords or keys.**

---

## Step 0 — Connect to the server (do this before every step)

1. On your Windows PC press **Start**, type **PowerShell** and open it.
2. Type:
   ```
   ssh <your-server-user>@<server-address>
   ```
   Example: `ssh admin@app.oxypc.com`. If it asks "Are you sure…", type `yes`.
   Then type your server password. **Nothing shows while you type. That is normal.**
3. Go to the app folder:
   ```
   cd /opt/oxypc
   ```

**How to edit a file with `nano`** (used below): the arrow keys move the cursor.
To save, press **Ctrl+O**, then **Enter**. To leave, press **Ctrl+X**.

---

## Step 1 — HTTPS cookies and HSTS (C1, E1, A11): nothing to do
The app does this by itself after the push. **Check:** in Chrome open the site,
press **F12**, open **Network**, reload, click the first line, then
**Response Headers**. You should see `strict-transport-security: max-age=15552000`.

---

## Step 2 — Replace the built-in secrets (A10, C5)

**2a. See which secrets need changing.** In Chrome, log in as admin and open
`https://app.oxypc.com/admin/system/health`.
Find **security_warnings**:
- `[]` (empty) → nothing to do. Skip to step 3.
- Otherwise each line names one setting. Do 2b only for the settings it names.

**2b. Make a new random value** (once for each setting named). In the server window:
```
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```
It prints a long random line. Select it with the mouse; that copies it.

**2c. Put it in the settings file:**
```
nano .env
```
Use the arrow keys to go to the end of the file and add one line for each setting
named (right-click pastes the value):

| Warning mentions | Line to add | Careful |
|---|---|---|
| OXYPC_SECRET_KEY | `OXYPC_SECRET_KEY=<random value>` | Logs everyone out once |
| OXYPC_API_KEY (OxyQC) | `OXYPC_API_KEY=<random value>` | Put the same key in every OxyQC app the same day, or IQC uploads stop |
| OXYPC_WA_SECRET (WhatsApp) | `OXYPC_WA_SECRET=<random value>` | Put the same value in the WhatsApp service |
| OXYPC_DATABASE_URL | — do step 4 instead | — |

If the line already exists, change it instead of adding a second one. Save
(**Ctrl+O**, **Enter**) and leave (**Ctrl+X**).

**2d. Restart the app:**
```
docker compose up -d --force-recreate
```
Wait 30 seconds, then:
```
curl -s localhost:8000/health
```
It must print `"status":"ok"` (or similar). Reload the health page:
**security_warnings** must now be `[]`.

**Undo:** `nano .env`, delete the line you added, then run the restart again.

---

## Step 3 — nginx: hide the version and use modern TLS (C1, E6)

**3a. Find the file:**
```
sudo grep -l "listen 443" /etc/nginx/sites-enabled/*
```
It prints a file name, for example `/etc/nginx/sites-enabled/oxypc`.
(If it says "No such file", the server has no nginx. Tell Claude.)

**3b. Open it:**
```
sudo nano /etc/nginx/sites-enabled/<file name from 3a>
```
Find the line with `listen 443`. Just below it add these two lines:
```
    server_tokens off;
    ssl_protocols TLSv1.2 TLSv1.3;
```
Save and leave.

**3c. Test the file, then reload nginx:**
```
sudo nginx -t
```
It must say **"syntax is ok"** and **"test is successful"**. Only then type:
```
sudo systemctl reload nginx
```
If the test fails, open the file again and remove the two lines.

**3d. Check that http goes to https:**
```
curl -sI http://app.oxypc.com | head -3
```
It must show `301` and `Location: https://…`.
Then on your PC open https://www.ssllabs.com/ssltest/, enter the address and
press Submit. The grade should be **A**.

---

## Step 4 — The app's database login gets fewer rights (C2, D4)

Today the app logs in to PostgreSQL as the owner of the tables, so a bug or a
stolen password could delete tables. After this step it can only read and change
rows.

**4a. Find the current database user name:**
```
grep DATABASE_URL .env
```
It shows something like `postgresql+asyncpg://`**`oxypc`**`:xxxx@localhost:5432/oxypc_db`.
The word between `//` and `:` is the **owner** (here `oxypc`). Write it down.
**Do not send this line to anyone: it has the password.**

**4b. Make a new password** for the new login (same command as 2b):
```
python3 -c "import secrets; print(secrets.token_hex(24))"
```
Copy it.

**4c. Create the new login.** Replace both placeholders, and keep the quotes
exactly as shown:
```
sudo -u postgres psql -d oxypc_db -v owner=<owner from 4a> -v app_pw="'<password from 4b>'" -f deploy/db_least_privilege.sql
```
It prints a few lines like `GRANT` and `ALTER DEFAULT PRIVILEGES`, and no `ERROR`.

**4d. Point the app at the new login:**
```
nano .env
```
- Find the `OXYPC_DATABASE_URL=…` line. Put `#` at its start, which turns it off
  but keeps it.
- Below it add three lines (`<old url>` = the old line's value after `=`):
```
OXYPC_DATABASE_URL=postgresql+asyncpg://oxypc_app:<password from 4b>@localhost:5432/oxypc_db
OXYPC_OWNER_DATABASE_URL=<old url>
OXYPC_AUTO_FIX=0
```
(If the old line had another host than `localhost`, use that same host.)
Save and leave. Restart as in **2d**.

**4e. Check:** open the health page. It must show `schema_in_sync: true`. Then open
the dashboard, the stock list and one device page; they must load.

**After any future push that adds a new table:**
```
docker compose exec oxypc-app python scripts/schema_fix_as_owner.py
```
**Undo:** `nano .env`, remove the `#` from the old line, delete the three new lines,
then restart.

---

## Step 5 — Nightly encrypted backups (E7)

Do this **after the push** (the app's backup page must know encrypted files).
Production (DRServer2) runs in Docker; these steps are for that.

**5a. Make one backup now and check it lands on the server:**
```
docker exec oxypc-app python /app/scripts/backup_db.py --no-prune
ls -lt /opt/oxypc/backups | head -3
```
The first command must end with **"Backup saved: oxypc_… .sql.gz"** and **"Done."**
The second must list that file. If either fails, stop and send Claude a screenshot.

**5b. Make the backup key:**
```
sudo mkdir -p /etc/oxypc
openssl rand -base64 48 | sudo tee /etc/oxypc/backup.key > /dev/null
sudo chmod 600 /etc/oxypc/backup.key
sudo cat /etc/oxypc/backup.key
```
The last command shows the key. **Save it in a password manager or a sealed note
off the server. Without it no encrypted backup can be restored.**

**5c. Install the nightly job (23:00 every night):**
```
echo "OXYPC_BACKUP_KEY_FILE=/etc/oxypc/backup.key" | sudo tee /etc/default/oxypc-backup
sudo cp deploy/oxypc-backup.sh /usr/local/bin/oxypc-backup
sudo chmod 755 /usr/local/bin/oxypc-backup
sudo cp deploy/oxypc-backup.service deploy/oxypc-backup.timer /etc/systemd/system/
sudo mkdir -p /etc/systemd/system/oxypc-backup.service.d
printf '[Unit]\nAfter=docker.service\n[Service]\nUser=root\nGroup=root\n' | sudo tee /etc/systemd/system/oxypc-backup.service.d/docker.conf
sudo systemctl daemon-reload
sudo systemctl enable --now oxypc-backup.timer
```

**5d. Run it once now and check:**
```
sudo systemctl start oxypc-backup.service
journalctl -u oxypc-backup -n 15 --no-pager
systemctl list-timers oxypc-backup.timer
```
The log must say **"Encrypted: …sql.gz.enc"**, and the timer must show a NEXT time
(tonight 23:00). In the admin **Database Backup** page the nightly backups show
with a green lock icon; a downloaded one opens only with the key from 5b. **Run
Backup Now** still makes a normal backup.

**5e. Copy backups off the server:** tell Claude where they should go (Google Drive,
another server or office NAS). Claude will send the exact steps for that place.

**5f. Restore test, once a month (a few minutes; live data is not touched):**
```
sudo OXYPC_BACKUP_KEY_FILE=/etc/oxypc/backup.key bash deploy/oxypc-restore-test.sh
```
It restores the newest backup into a throwaway database, shows row counts, deletes
it, and must end with **"Restore test OK"**. Note the date.

---

## Step 6 — Exposed files check (E11)
Claude can do this from the browser after the push. Just ask. To run it yourself
on a PC with **Git Bash**:
```
bash scripts/probe_exposed_files.sh https://app.oxypc.com
```
It must end with **PASS — nothing exposed**.

---

## Step 7 — Ports, SSH and updates (E6)

**7a. See what is open:**
```
sudo ss -tlnp
```
Send Claude a screenshot. It shows only port numbers and programs, no secrets.
Only **22, 80, 443** should face the internet. PostgreSQL (5432) and the app (8000)
must show `127.0.0.1` or the internal address, not `0.0.0.0`.

**7b. Firewall:**
```
sudo ufw status
```
If it says "inactive", tell Claude **before** turning it on. A wrong rule can lock
you out.

**7c. Updates** (after hours, takes 5–15 minutes):
```
sudo apt update && sudo apt upgrade -y
```
If it then says "System restart required", run `sudo reboot`. Wait 2 minutes and
check that the site opens.

**7d. SSH by key instead of password:** Claude will guide this live. Do it only
with Claude in the chat, because a mistake can lock you out of the server.

---

## If a page stops working after the push (browser security policy, C9)
Symptom: a button does nothing; F12 → Console says "Refused to execute".
Emergency switch, no code change: `nano .env`, add `OXYPC_CSP_ENFORCE=0`, then
restart (2d). Then tell Claude which page.
