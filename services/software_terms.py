"""Software Terms pages (2026-11-29, DPDP Act readiness).

Staff-editable terms and policy pages shown under "Software Terms" in the sidebar:
Terms of Use, Data Safety, Privacy Terms, Data Grievance, Software Policies — and any page
an editor adds. Stored in app_settings (no schema change):
    terms_pages      JSON list [{slug, title, icon, public}] (order = list order)
    terms:<slug>     the page text (simple formatting, utils/simple_md.py)
Until a page is saved, the built-in draft below is shown.

A page marked "public" can also be read without login at /terms/p/<slug>, so
customers and partners can see the privacy notice and grievance contact.
Viewing: every logged-in user. Add / edit / delete: admin, or a role given
Software Terms with Add / Edit / Delete ticked in the Permission Matrix.
"""
import json
import re

LIST_KEY = "terms_pages"
PREFIX = "terms:"
MODULE = "software_terms"

DRAFT_NOTE = ("*Draft prepared 29 Nov 2026 (general software terms, IT Act 2000 and DPDP Act 2023). "
              "Fill in every [bracket] and have it reviewed by a lawyer before marking it public.*")

DEFAULT_PAGES = [
    {"slug": "terms-of-use", "title": "Terms of Use", "icon": "bi-file-earmark-text", "public": False},
    {"slug": "data-safety", "title": "Data Safety", "icon": "bi-shield-lock", "public": False},
    {"slug": "privacy-terms", "title": "Privacy Terms", "icon": "bi-file-earmark-lock", "public": False},
    {"slug": "data-grievance", "title": "Data Grievance", "icon": "bi-person-raised-hand", "public": False},
    {"slug": "software-policies", "title": "Software Policies", "icon": "bi-journal-check", "public": False},
]

DEFAULT_TEXT = {
"terms-of-use": DRAFT_NOTE + """

# Terms of use

These terms apply to everyone who signs in to the OxyPC Inventory software ("the software"), owned and run by [OxyPC Computers Pvt Ltd] ("OxyPC"). By signing in you agree to them.

## 1. Who may use it
Only people given a login by OxyPC: staff, contractors, and dealers or partners using the partner portal. Access is for OxyPC business only and may be changed or removed at any time.

## 2. Your account
- Keep your login and password secret; you are responsible for all activity under your account.
- Tell [IT contact] at once if you think someone else has used it.
- Follow the **Software Policies** and **Data Safety** pages.

## 3. Proper use
You agree not to:
- use the software for anything unlawful or outside your work;
- try to reach data or pages you are not permitted to, or get around security;
- upload harmful files, or copy, resell or reverse-engineer the software;
- enter false or misleading information.

## 4. Data and confidentiality
- All business data in the software (stock, prices, customers, dealers, reports) belongs to OxyPC and is confidential, during and after your work with OxyPC.
- Personal data is handled as set out in **Privacy Terms**.

## 5. Ownership
The software, its design, code and content belong to OxyPC [and its licensors]. Using it gives you no ownership rights.

## 6. Availability
OxyPC aims to keep the software available but does not promise it will always be free of errors or interruptions. Planned maintenance is announced where possible. Check important figures before acting on them.

## 7. Monitoring
Use of the software is logged (logins, changes, exports) for security and audit, as described in **Software Policies**.

## 8. Suspension
OxyPC may suspend or end access at once for misuse, a security risk, or when your role or contract ends.

## 9. Changes to these terms
OxyPC may update these terms; the date of the last change is shown on this page. Continuing to use the software means you accept the updated terms.

## 10. Law
These terms are governed by the laws of India, including the Information Technology Act 2000. Courts at [city] have jurisdiction.

## Contact
[IT / admin contact name, email, phone]
""",
"data-safety": DRAFT_NOTE + """

# How we keep data safe

OxyPC Computers protects the personal data held in this software with reasonable security safeguards, as required by the Digital Personal Data Protection Act 2023.

## Safeguards in place
- One personal login per staff member; passwords stored only as secure hashes and never shown.
- Role-based access: each person sees only the pages and records their job needs (Permission Matrix).
- Optional 2-Step Login (authenticator app) for selected roles.
- Automatic sign-out after 3 hours with no activity; sign-out ends the session at once.
- Every add, change and delete is recorded in the audit log with who and when.
- Logs of access are kept for at least one year.
- Uploaded files are checked for type and size.
- Alerts to admins on many failed logins, locked accounts and very large exports.
- Regular backups of the database, kept encrypted and away from the server: [backup schedule].

## If something goes wrong (personal data breach)
1. Staff report any suspected breach at once to [incident lead name, phone].
2. Access is blocked, evidence kept and the cause fixed.
3. Affected people are told without delay, through their registered phone or email.
4. The Data Protection Board of India is informed without delay, with a full report within 72 hours.

## Your part
- Never share your login or write passwords down.
- Lock your screen when you leave your desk.
- Only download or export data you need for your work.
""",
"privacy-terms": DRAFT_NOTE + """

# Privacy notice

**Who we are:** [OxyPC Computers Pvt Ltd, registered address], the Data Fiduciary for the personal data described here.

## What personal data we collect
- Customers: name, phone, email, billing and delivery address, GSTIN, purchase, warranty and service history.
- Dealers and trade partners: business and contact details, KYC documents (GSTIN, PAN, bank cheque, director ID).
- Leads and contacts: name, phone, email, company and call notes.
- Staff: name, username, role and activity in this software.

## Why we use it
- To sell, rent, deliver, invoice and service devices, and to handle returns and warranty.
- To verify dealers (KYC) and manage credit.
- To keep records required by law (for example GST and accounting records).
- To contact you about offers — only if you have agreed, and you can stop at any time.

## How long we keep it
Only as long as needed for these purposes or as the law requires (for example invoices for 8 years). After that it is deleted or made anonymous.

## Who we share it with
Only service providers who help us run the business (hosting, delivery, payment, SMS / email), under contracts that require them to protect it, and authorities when the law requires.

## Your rights
You may ask to see a summary of your data, correct it, have it erased (where the law allows), withdraw consent, or nominate someone to act for you. See **Data Grievance** for how to ask.

## Withdraw consent
Write to [privacy email] or call [phone]. Withdrawing is as easy as giving consent.
""",
"data-grievance": DRAFT_NOTE + """

# Data requests and grievances

If you have a question or complaint about how OxyPC Computers uses your personal data, or want to use your rights, contact:

**Grievance contact:** [name, designation]
**Email:** [privacy email]
**Phone:** [phone], [working hours]
**Address:** [registered address]

## What you can ask for
- A summary of the personal data we hold about you and how we use it.
- Correction or completion of wrong or missing data.
- Erasure of your data, unless we must keep it by law.
- Withdrawal of consent for marketing.
- Nominating another person to act for you.

## How we handle it
1. We acknowledge your request within [2 working days].
2. We may ask you to confirm your identity.
3. We reply within 90 days at the latest.

If you are not satisfied with our reply, you may complain to the Data Protection Board of India.

## For staff
Log every request received (date, person, what they asked, reply date) and pass it to the grievance contact the same day.
""",
"software-policies": DRAFT_NOTE + """

# Software policies

These rules apply to everyone who uses the OxyPC Inventory software: staff, contractors, dealers and partners using the partner portal.

## 1. Accounts and passwords
- One login per person. Never share your login or let anyone work under it; you are responsible for everything done with it.
- Passwords: at least 8 characters with letters and numbers, not your name or username. Change it at once if you think someone knows it.
- After an admin resets your password you must set your own at the next login.
- Use 2-Step Login where it is turned on for your role.
- The software signs you out after 3 hours with no activity. Lock your screen when you leave your desk.

## 2. Access and roles
- Access is given by job role. Extra rights only through the Permission Matrix, approved by [approver].
- Ask for access through your manager; never use another person's login to reach a page.
- Leavers are deactivated on their last day; role changes are applied the same day.
- Access is reviewed every quarter.

## 3. Acceptable use
- Use the software only for OxyPC work.
- Do not try to get around permissions, test security, or open records you have no reason to see.
- Do not enter false data, delete records to hide mistakes, or change prices or stock without authority.
- Do not install tools, scripts or browser add-ons that read or change the software's pages.
- Do not copy the software, its code or its screens for use outside OxyPC.

## 4. Data handling
- Customer, dealer, lead and staff data is confidential. Use it only for the task in hand.
- Export or download only what you need, keep files on company devices, and delete them when done. Large exports alert the admins.
- Never send personal data, KYC documents or price lists through personal WhatsApp, email or cloud drives.
- Printouts with personal data are shredded, not binned.

## 5. Devices and networks
- Use the software on company devices or devices approved by [IT contact], with up-to-date OS and antivirus.
- Do not use the software on public or shared computers. Be careful on public Wi-Fi.
- Report a lost or stolen device at once.

## 6. Keeping data (retention)
- Invoices, sales and accounts: 8 years (GST / Companies Act).
- Dealer KYC documents: while the dealer is active, then [period].
- Leads with no activity: [period], then deleted or anonymised.
- Login and audit logs: at least 1 year.
- Backups: [schedule], kept encrypted and away from the server; restore tested every [period].

## 7. Changes to the software
- New features and fixes are tested on the Testing and Staging servers before going live.
- Production changes are made only by [named people], with a record of what changed.
- Users are told about changes that affect their work.

## 8. Monitoring
Activity in the software (logins, changes, exports) is recorded in audit logs to keep data safe and to investigate problems. Records may be reviewed by authorised staff.

## 9. Reporting problems
- Security problems (shared password, lost device, data sent to the wrong person, strange activity): tell [incident lead, phone] at once.
- Software problems and requests: raise a Ticket.

## 10. Breaking these policies
Misuse may lead to loss of access and disciplinary action, and where the law is broken (for example the IT Act 2000), to legal action.
""",
}

_cache = {"pages": [dict(p) for p in DEFAULT_PAGES]}


def slugify(title: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    return s[:40] or "page"


def cached_pages():
    """Sidebar list (Jinja global) — refreshed at startup, every few minutes
    and on every Software Terms page load/save."""
    return _cache["pages"]


async def load_pages(db):
    from models.settings import AppSetting
    row = await db.get(AppSetting, LIST_KEY)
    pages = None
    if row and row.value:
        try:
            pages = [p for p in json.loads(row.value) if p.get("slug") and p.get("title")]
        except ValueError:
            pages = None
    if pages is None:
        pages = [dict(p) for p in DEFAULT_PAGES]
    _cache["pages"] = pages
    return pages


async def save_pages(db, pages, by):
    from models.settings import AppSetting
    row = await db.get(AppSetting, LIST_KEY)
    val = json.dumps(pages)
    if row is None:
        db.add(AppSetting(key=LIST_KEY, value=val, updated_by=(by or "")[:50], description="Software Terms pages"))
    else:
        row.value, row.updated_by = val, (by or "")[:50]
    _cache["pages"] = pages


async def get_text(db, slug):
    """(text, updated_by, updated_at) — the built-in draft if never saved."""
    from models.settings import AppSetting
    row = await db.get(AppSetting, (PREFIX + slug)[:50])
    if row is None:
        from services import whitelabel as _wl   # the built-in draft names this installation's company
        return _wl.text(DEFAULT_TEXT.get(slug, "")), None, None
    return row.value or "", row.updated_by, row.updated_at


async def set_text(db, slug, text, by):
    from models.settings import AppSetting
    key = (PREFIX + slug)[:50]
    row = await db.get(AppSetting, key)
    if row is None:
        db.add(AppSetting(key=key, value=text, updated_by=(by or "")[:50], description="Software Terms page"))
    else:
        row.value, row.updated_by = text, (by or "")[:50]


async def delete_text(db, slug):
    from models.settings import AppSetting
    row = await db.get(AppSetting, (PREFIX + slug)[:50])
    if row is not None:
        await db.delete(row)


def can_edit(user, action="edit") -> bool:
    """Admin, or a role with Software Terms explicitly enabled AND the action
    ticked. Stricter than the matrix default so nobody can edit by accident."""
    from models.role_permissions import has_explicit_perm, has_perm
    role = getattr(user.role, "value", None) or str(user.role)
    if role == "admin":
        return True
    return has_explicit_perm(role, MODULE) and has_perm(role, MODULE, action)
