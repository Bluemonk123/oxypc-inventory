# White-label install — a new company on its own server

How to set this application up for another company. Each company gets its own
server, its own database and its own copy of the code, so no data is shared
between companies. Everything a user sees (names, logos, colours) is set from
inside the application after the first sign-in; this runbook covers the part
that has to be done on the server first.

Tested on 2026-12-12 against an empty database: setup, first start, sign-in,
branding, and all 139 sidebar pages opened without an error.

The base server steps (Ubuntu, PostgreSQL, nginx, SSL, the service, backups)
are the same as in `deploy/DEPLOY.md`. This file lists only what differs for a
new company.

---

## 1. What you need from the company

| Item | Used for |
|---|---|
| Web address (e.g. `erp.company.com`) and access to its DNS | nginx, SSL certificate |
| Legal company name, address, GSTIN, state, phone, email | White-label Settings, Company Setting |
| Main entity name (short, e.g. `Acme Refurb`) | First entity in Master Data, default entity for new stock |
| Logos: one for dark backgrounds, one for light, a square icon (PNG 512 × 512) | White-label Settings → Logos |
| Brand colours (optional) | Extra Settings → System Colors |
| Sending mailbox (optional) | Extra Settings → Email |
| Name of the person who will be the first admin | `setup_db.py` |

## 2. Server and database

Follow `deploy/DEPLOY.md` sections 1 to 3 (DNS, base setup, PostgreSQL) with the
company's own values. Create an **empty** database. Do not copy any OxyPC data.

## 3. Code and environment file

Follow `deploy/DEPLOY.md` section 4 to copy the code and build the virtual
environment. Then, in `/opt/oxypc/.env`, set the usual values **plus the one
white-label line**:

```bash
OXYPC_DATABASE_URL=postgresql+asyncpg://<db user>:<db password>@localhost:5432/<db name>
OXYPC_SECRET_KEY=<python3 -c "import secrets; print(secrets.token_hex(32))">
OXYPC_API_KEY=<a new key for this company's OxyQC programs>
OXYPC_COOKIE_SECURE=1
OXYPC_PUBLIC_URL=https://erp.company.com

# White-label: this company's main entity. Set it BEFORE the first start, so
# the database is seeded with this entity and not OxyPC's three.
OXYPC_PRIMARY_ENTITY=Acme Refurb
```

Generate a new secret key and a new API key for every company. Never reuse
OxyPC's.

Optional: `OXYPC_OWNER_USERS=admin` limits the White-label Settings page to the
named admin logins (comma-separated). Without it, every admin can open it.

## 4. First-time database setup

```bash
cd /opt/oxypc && source venv/bin/activate
python setup_db.py
```

It creates the tables, asks for the first admin's username, full name and
password (10 characters or more; there is no default password), and seeds
Master Data. The company's admin should type the password themselves.

Unattended alternative: put `OXYPC_SETUP_ADMIN_PASSWORD` (and optionally
`OXYPC_SETUP_ADMIN_USERNAME`, `OXYPC_SETUP_ADMIN_FULL_NAME`) in the shell
environment for that one command, then remove it. Without a terminal and
without that setting, the script stops and creates no admin.

Check: Master Data → Entity should list only the company's main entity.

## 5. Start, then nginx, SSL and backups

`deploy/DEPLOY.md` sections 5 to 7, with the company's web address. On first
start the application creates any remaining tables by itself
(`OXYPC_AUTO_FIX`, on by default). Confirm with:

```bash
curl -s http://127.0.0.1:8000/health
```

## 6. Branding, inside the application

Sign in as the admin and open **Admin Settings → White-label Settings**. Until
this step is done, the login page shows the built-in name and logo.

1. **Registered company**: legal name, address, GSTIN, state, phone, email,
   website, main entity (must match the entity from step 3).
2. **Brand**: product name, short name, sign-off name, Assistant name.
3. **Installable app**: app name and short name.
4. **Logos**: dark logo, light logo, browser tab icon, app icon.
5. **Other setup pages**: work down the links on the same page:
   - Company Setting: billing entities with GSTIN, bank details, document logo,
     dispatch locations.
   - Terms & Conditions, Master Data, Cost Config.
   - System Colors (including the single Tint tile colour), Sidebar Config,
     Page Title Config.
   - Email.
   - Users, Permission Matrix, sign-in security, Attendance & Group Config,
     Trade Partner Settings.

A saved change shows at once. Sign out and check the login page: the name,
logo and browser tab icon should be the company's.

## 7. The separate programs

| Program | What to change for the company | Where |
|---|---|---|
| Care agent (Windows) | Nothing: the name is neutral ("Device Care Agent") and the installer asks for the server address | One installer for every company (`care_agent_windows/README.md`) |
| OxyQC inspector (Windows / Mac) | `AGENT_BRAND`; server address and API key in its config | `oxyqc-agent/oxyqc_agent.py`, then rebuild |
| FieldOps | Nothing; it carries no company name | — |

The two Windows programs must be rebuilt on a Windows machine for each company.
As of 2026-12-12 these two changes compile but have not been built or run as
programs; build and test one before giving it to a client.

## 8. Hand-over checklist

- [ ] Signed out: login page shows the company's name, logo and tab icon.
- [ ] Installing the app from the login page shows the company's app name and icon.
- [ ] A test invoice and a test quotation print with the company's name, GSTIN and logo.
- [ ] Master Data → Entity lists only the company's entities.
- [ ] A new stock entry gets the company's main entity by default.
- [ ] If email is set up: the test email arrives, with the company's tag in the subject.
- [ ] The admin has changed nothing they were not shown: no OxyPC user, key or password exists on this server.
- [ ] Nightly backup ran once and the restore test passed (`deploy/oxypc-restore-test.sh`).

## What stays "OxyPC" and is not visible to users

Setting names (`OXYPC_…`), the database and backup file names, the systemd
service name, and code
comments. Renaming them would break existing installs and changes nothing a
user sees.

## Known limits

- QA / UAT pages and the handbook PDFs under QA are OxyPC's own documents and
  still name OxyPC. Hide the QA module for the company in the Permission
  Matrix, or regenerate the documents.
- The change history page lists past OxyPC releases by name.
- Updates: each company's server is updated separately from the same code.
