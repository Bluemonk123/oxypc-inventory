# OxyPC — Security Incident Plan & Access Review

Draft 29 Nov 2026, contacts filled 6 Dec 2026 (Data Security Checklist E10 — incident plan & people access).
Owner: Pankaj (Director). Single point of contact for now: Vipin Gupta. Review every 6 months
and whenever a person or a server changes.

---

## Part 1 — Incident response

An *incident* is anything that may have exposed, changed or destroyed OxyPC data
without permission: a stolen or shared password, a lost laptop/phone with a
logged-in session, an unknown admin action in the audit log, ransomware, a
server breach, data sent to the wrong person.

### Who

| Role | Name | Phone | Email |
|---|---|---|---|
| Decides (incident lead) | Vipin Gupta | +91 91237 98572 | vipin.gupta@oxypc.com |
| Technical lead (servers, app) | Vipin Gupta | +91 91237 98572 | vipin.gupta@oxypc.com |
| Backup technical contact | Vipin Gupta (single point of contact for now) | +91 91237 98572 | vipin.gupta@oxypc.com |
| Informs customers / partners | Vipin Gupta | +91 91237 98572 | vipin.gupta@oxypc.com |

### Signs to watch

- Bell alerts to admins: **Many failed logins**, **Account locked**, **Large export**.
- Audit log entries nobody recognises (Admin → Audit Log): deletes, role or
  permission changes, `MFA_RESET`, `MFA_ROLE_OFF`.
- `/admin/system/health` shows `security_warnings`.
- Staff report a login they did not make, or data they did not change.

### Steps (first hour)

1. **Tell the incident lead** at once — phone, not email.
2. **Contain** (technical lead):
   - Disable the affected user in User Management (status off) — their
     session stops on the next page load.
   - Reset their password; if they use 2-Step Login, press **Reset** in
     Master Data → MFA.
   - Suspect a server or the login key itself? Change `OXYPC_SECRET_KEY` in
     the server's `.env` and restart — **everyone** is logged out (and must
     re-scan MFA QR codes).
   - Server compromised? Disconnect it from the network; do not wipe it.
3. **Keep evidence**: export the audit log and login logs for the period;
   take a database backup copy before any repair; note times and what was seen.
4. **Check scope**: which records/tags/customers were seen, changed or exported
   (audit log + export alerts).

### Within 24 hours

5. **Repair**: restore changed data from backup (see `docs/backup-runbook.md`),
   patch the cause, rotate any exposed secrets (DB password, `OXYPC_API_KEY`,
   `OXYPC_SECRET_KEY`).
6. **Decide on informing**: customers / trade partners whose personal data was
   exposed. Under India's DPDP Act 2023 a personal-data breach must be reported
   to the Data Protection Board and the affected people — **take legal advice
   on timing and wording**.
7. **Write it up** (1 page): what happened, when, impact, what was done, what
   changes so it doesn't happen again. Keep with this runbook.

---

## Part 2 — People & access

### Rules

- **One login per person.** No shared accounts (no "store", "qc1" logins
  used by several people).
- **Least access.** Give the role that fits the job; extra rights through the
  Permission Matrix only when needed.
- **Leavers same day.** On an employee's last day: User Management → status
  **off** (don't delete — the audit history must keep their name), reset MFA,
  collect devices.
- **Movers.** On a role change, change the role the same day; remove old
  extra permissions.
- **Server access** (SSH / Windows admin / database): named people only,
  personal keys/accounts, listed below.

### Server access list

| Server | Purpose | People with admin / SSH access | Access type (SSH key / Windows admin / DB) |
|---|---|---|---|
| 172.16.20.28 (DRServer2) — app.oxypc.com | Production (Docker: oxypc-app, oxypc-db) | Vipin Gupta | SSH with sudo; database through `docker exec oxypc-db` |
| 10.199.206.109 — app.oxypc.org | Staging (office network only) | Vipin Gupta | SSH with sudo; database |
| Testing PC | Testing | Vipin Gupta | Windows admin |

### Quarterly access review (15 min)

Every Jan / Apr / Jul / Oct — by Vipin Gupta:

1. User Management → list active users. Anyone who has left? → status off.
2. Anyone with **admin** who doesn't need it? → change role.
3. Master Data → MFA: is 2-Step Login on for admin (recommended)? Any user
   with "Setup not finished" for weeks?
4. `/admin/system/health` → `security_warnings` empty?
5. Server access list above still correct?
6. Note the date and result here:

| Date | Reviewed by | Changes made |
|---|---|---|
| Jan 2027 (first review due) | Vipin Gupta | — |

---

## Sign-off

Approved by management (Director): ______________________  Date: ____________
