"""Email to ticket (2026-12-17, Pankaj).

Emails sent to the support mailbox become tickets on the Ticket Board, and
replies to our ticket emails are added to the ticket they belong to. Built on
the existing ticket tables — Ticket (channel "email", requester_email),
TicketMessage (email_message_id) and TicketAttachment — no new tables.

Mailbox, two ways (Admin Settings -> Email -> Incoming email):
  imap  — Gmail (imap.gmail.com, 993, App Password) or any IMAP server;
  graph — Microsoft 365 through Microsoft Graph with the main mailbox's
          Tenant ID / Client ID / Client Secret. Needs the Mail.ReadWrite
          application permission on the support mailbox. (Microsoft has
          switched off password sign-in for IMAP, so 365 goes this way.)

Each check: UNSEEN / unread messages in the folder, at most 50, each handled
then marked read so it is never handled twice; the Message-ID is also saved
(TicketMessage.email_message_id) and a repeat is skipped. A database advisory
lock stops two checks running at once, even with several workers or servers
sharing a database. Runs every N minutes from main.py and from "Check now".

Settings come from os.environ (OXYPC_INBOX_*), saved encrypted in the
database by services/email_store.py like the outgoing mailboxes.
"""
from __future__ import annotations

import asyncio
import email
import html as _html
import imaplib
import json
import logging
import os
import re
import secrets
import ssl
import time
from datetime import timedelta
from email import policy
from email.utils import getaddresses, parseaddr
from pathlib import Path

from sqlalchemy import func, select, text

from utils.timezone import app_now

log = logging.getLogger("email_inbox")

STATUS_KEY = "email_inbox_status"       # AppSetting: last check (time, error, results)
SINCE_KEY = "email_inbox_since"         # AppSetting: when it was turned on — older mail is left alone
LOCK_ID = 739104211                     # pg advisory lock for "a check is running"
MAX_PER_CHECK = 50
MAX_BODY = 5000
MAX_EML_BYTES = 20 * 1024 * 1024
MAX_FILES = 10
MAX_FILE_BYTES = 10 * 1024 * 1024
RATE_PER_HOUR = 20
EMAIL_USER = "email"                     # Raised By for senders who are not app users
INTERVALS = (1, 2, 5, 10, 15)
UPLOAD_DIR = Path("uploads/tickets")


# ── settings ────────────────────────────────────────────────────────────────

def settings() -> dict:
    g = lambda k: (os.environ.get(f"OXYPC_INBOX_{k}") or "").strip()  # noqa: E731
    method = "graph" if g("METHOD").lower() == "graph" else "imap"
    port = g("PORT")
    interval = g("INTERVAL")
    return {
        "enabled": g("ENABLED") == "1",
        "method": method,
        "address": g("ADDRESS").lower(),
        "host": g("HOST"),
        "port": int(port) if port.isdigit() else 993,
        "ssl": g("SSL") != "0",
        "user": g("USER"),
        "password": os.environ.get("OXYPC_INBOX_PASSWORD") or "",
        "folder": g("FOLDER") or "INBOX",
        "interval": int(interval) if interval.isdigit() and int(interval) in INTERVALS else 5,
    }


def ready(cfg: dict | None = None) -> bool:
    cfg = cfg or settings()
    if not ("@" in cfg["address"]):
        return False
    if cfg["method"] == "graph":
        from services import email_notify as en
        m = en.settings()
        return bool(m["tenant_id"] and m["client_id"] and m["client_secret"])
    return bool(cfg["host"] and cfg["user"] and cfg["password"])


def support_address() -> str:
    """The address people write to — shown on the sign-in page; '' when off."""
    cfg = settings()
    return cfg["address"] if cfg["enabled"] and ready(cfg) else ""


def _own_addresses() -> set:
    """Our own sending / support addresses — mail from them is never a ticket."""
    from services import email_notify as en
    out = {settings()["address"]}
    for c in (en.settings(), en.backup_settings()):
        for v in (c.get("from"), c.get("user")):
            a = parseaddr(v or "")[1].lower()
            if a:
                out.add(a)
    return {a for a in out if a}


# ── pure helpers (unit-tested in tests/test_email_inbox.py) ─────────────────

_AUTO_LOCALPARTS = ("mailer-daemon", "postmaster", "no-reply", "noreply", "do-not-reply", "donotreply",
                    "bounce", "bounces", "notification", "notifications", "alert", "alerts", "cpanel",
                    "root", "daemon", "auto-reply", "autoreply", "automailer", "newsletter")


def automatic_reason(msg, sender: str, own: set | None = None) -> str:
    """Why this email must not become a ticket (mail loops, robots), or ''."""
    h = lambda k: (msg.get(k) or "").strip().lower()  # noqa: E731
    if h("Auto-Submitted") and h("Auto-Submitted") != "no":
        return f"automatic email (Auto-Submitted: {h('Auto-Submitted')})"
    if h("Precedence") in ("bulk", "junk", "list", "auto_reply"):
        return f"bulk / automatic email (Precedence: {h('Precedence')})"
    for k in ("X-Autoreply", "X-Autorespond", "X-Auto-Response-Suppress-Ticket", "List-Id", "List-Unsubscribe"):
        if msg.get(k):
            return f"automatic / mailing-list email ({k})"
    if h("X-Auto-Response-Suppress") in ("all", "oof, autoreply", "autoreply"):
        return "automatic reply"
    s = (sender or "").lower()
    if not s or "@" not in s:
        return "no sender address"
    local, _, dom = s.partition("@")
    if local in _AUTO_LOCALPARTS or any(local.startswith(p + "+") or local.startswith(p + ".") for p in _AUTO_LOCALPARTS):
        return f"automatic sender ({s})"
    if "cpanel" in dom or "whm" in local:
        return "hosting control-panel notice"
    if own and s in own:
        return "sent from our own mailbox"
    subj = h("Subject")
    if subj.startswith(("automatic reply", "auto reply", "auto-reply", "out of office", "undeliverable",
                        "delivery status notification", "mail delivery failed", "returned mail")):
        return "automatic reply / bounce (subject)"
    return ""


_PREFIX = re.compile(r"^\s*(?:(?:re|fwd?|fw|aw|wg|sv|antw)\s*(?:\[\d+\])?\s*:\s*|\[[^\]]{0,60}\]\s*)+", re.I)


def clean_subject(subj: str) -> str:
    """Drop Re:/Fwd:/Fw:/AW:/WG: prefixes and [tags] at the front."""
    s = " ".join((subj or "").split())
    prev = None
    while prev != s:
        prev = s
        s = _PREFIX.sub("", s).strip()
    return s[:200]


_QUOTE_STARTS = [
    re.compile(r"^\s*On .{1,300}wrote:\s*$", re.I),
    re.compile(r"^\s*-{2,}\s*Original Message\s*-{2,}", re.I),
    re.compile(r"^\s*-{2,}\s*Forwarded message\s*-{2,}", re.I),
    re.compile(r"^\s*_{10,}\s*$"),
    re.compile(r"^\s*From:\s.+", re.I),          # Outlook "From: / Sent: / To:" block
    re.compile(r"^\s*Sent from my (iPhone|Android|mobile)", re.I),
]


def strip_quotes(body: str) -> str:
    """Only the new text of an email: stops at the quoted earlier conversation
    ("On … wrote:", "-----Original Message-----", an Outlook From:/Sent:
    block) and drops lines starting with ">". Max 5000 characters."""
    out = []
    lines = (body or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for i, ln in enumerate(lines):
        if any(p.match(ln) for p in _QUOTE_STARTS):
            # A "From:" line counts only as the start of an Outlook header block.
            if ln.strip().lower().startswith("from:"):
                nxt = " ".join(lines[i + 1:i + 4]).lower()
                if not any(k in nxt for k in ("sent:", "date:", "to:", "subject:")):
                    out.append(ln)
                    continue
            break
        # Gmail sometimes wraps "On … wrote:" over two lines.
        if ln.strip().lower().startswith("on ") and i + 1 < len(lines) and lines[i + 1].strip().lower().endswith("wrote:"):
            break
        if ln.lstrip().startswith(">"):
            continue
        out.append(ln)
    text_ = "\n".join(out).strip()
    text_ = re.sub(r"\n{3,}", "\n\n", text_)
    return text_[:MAX_BODY]


def html_to_text(h: str) -> str:
    h = re.sub(r"(?is)<(script|style|head)[^>]*>.*?</\1>", "", h or "")
    h = re.sub(r"(?i)<br\s*/?>", "\n", h)
    h = re.sub(r"(?i)</(p|div|tr|li|h[1-6]|blockquote)>", "\n", h)
    h = re.sub(r"(?i)<blockquote[^>]*>", "\n> ", h)
    h = re.sub(r"<[^>]+>", "", h)
    h = _html.unescape(h).replace("\xa0", " ")
    return re.sub(r"[ \t]+\n", "\n", h)


_TICKET_IN_HEADER = re.compile(r"ticket-(\d{6,10})-", re.I)
_TICKET_IN_SUBJECT = re.compile(r"(?:\bticket\s*(?:no\.?|number|#)?\s*:?\s*#?|#)(\d{8})\b", re.I)


def ticket_no_from(msg) -> tuple[str, str]:
    """(ticket number, 'header' | 'subject' | '') for a reply."""
    hdr = " ".join(str(msg.get(k) or "") for k in ("In-Reply-To", "References"))
    m = _TICKET_IN_HEADER.search(hdr)
    if m:
        return m.group(1), "header"
    m = _TICKET_IN_SUBJECT.search(str(msg.get("Subject") or ""))
    if m:
        return m.group(1), "subject"
    return "", ""


_REQUESTOR = re.compile(r"^\s*requester\s*[:\-–]\s*(.+)$|^\s*requestor\s*[:\-–]\s*(.+)$", re.I | re.M)


def requestor_line(body: str) -> str:
    """The address in a "Requestor - person@company.com" / "Requester:" /
    "Name <email>" line, lower-case, or ''."""
    m = _REQUESTOR.search(body or "")
    if not m:
        return ""
    val = (m.group(1) or m.group(2) or "").strip()
    addrs = [a for _n, a in getaddresses([val]) if "@" in a]
    if not addrs:
        found = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", val)
        return found.group(0).lower() if found else ""
    return addrs[0].strip().lower()


def body_text(msg) -> str:
    part = msg.get_body(preferencelist=("plain",))
    if part is not None:
        try:
            return part.get_content()
        except Exception:   # noqa: BLE001 — bad charset
            return (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
    part = msg.get_body(preferencelist=("html",))
    if part is not None:
        try:
            return html_to_text(part.get_content())
        except Exception:   # noqa: BLE001
            return html_to_text((part.get_payload(decode=True) or b"").decode("utf-8", "replace"))
    return ""


# ── attachments ─────────────────────────────────────────────────────────────

def _attachments(msg) -> list:
    """[(filename, bytes)] real attachments; inline / embedded pictures skipped."""
    out = []
    for part in msg.iter_attachments():
        disp = (part.get_content_disposition() or "").lower()
        if disp == "inline" and part.get_content_maintype() == "image":
            continue                                   # signature logos, pasted pictures
        if part.get("Content-ID") and disp != "attachment":
            continue
        name = part.get_filename() or ""
        try:
            data = part.get_payload(decode=True) or b""
        except Exception:   # noqa: BLE001
            data = b""
        if name and data:
            out.append((name, data))
    return out


def _save_files(ticket_no: str, files: list) -> tuple[list, list]:
    """Save allowed files (same types + byte check as the Raise Ticket form).
    Returns ([(name, mime, size, path)], [skipped notes])."""
    from routers.tickets import ATTACH_EXT, _magic_ok
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    saved, skipped = [], []
    for i, (name, data) in enumerate(files, start=1):
        clean = Path(name).name[:120]
        ext = clean.rsplit(".", 1)[-1].lower() if "." in clean else ""
        fam = ATTACH_EXT.get(ext)
        if len(saved) >= MAX_FILES:
            skipped.append(f"{clean} (more than {MAX_FILES} files)")
        elif not fam:
            skipped.append(f"{clean} (file type not allowed)")
        elif len(data) > MAX_FILE_BYTES:
            skipped.append(f"{clean} (over {MAX_FILE_BYTES // (1024 * 1024)} MB)")
        elif not _magic_ok(data[:16], fam):
            skipped.append(f"{clean} (content does not match .{ext})")
        else:
            dest = UPLOAD_DIR / f"tkt_{ticket_no}_m{i}_{int(time.time())}_{secrets.token_hex(3)}.{ext}"
            dest.write_bytes(data)
            saved.append((clean, None, len(data), "/" + str(dest).replace("\\", "/")))
    return saved, skipped


def _save_eml(ticket_no: str, raw: bytes):
    if len(raw) > MAX_EML_BYTES:
        return None
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    dest = UPLOAD_DIR / f"tkt_{ticket_no}_email_{int(time.time())}_{secrets.token_hex(3)}.eml"
    dest.write_bytes(raw)
    return ("Full email.eml", "message/rfc822", len(raw), "/" + str(dest).replace("\\", "/"))


# ── handle one email ────────────────────────────────────────────────────────

async def _user_by_email(db, addr: str):
    from models.user import User
    if not addr:
        return None
    return (await db.execute(select(User).where(func.lower(User.email) == addr.lower(),
                                                User.status == True))).scalars().first()  # noqa: E712


async def handle(db, raw: bytes) -> dict:
    """One email -> {"from", "subject", "result", "ticket"}. Commits."""
    from models.ticket import Ticket, TicketAttachment, TicketMessage
    msg = email.message_from_bytes(raw, policy=policy.default)
    name, sender = parseaddr(str(msg.get("From") or ""))
    sender = sender.strip().lower()
    subj_raw = str(msg.get("Subject") or "")
    res = {"from": sender or "(none)", "subject": subj_raw[:150], "result": "", "ticket": ""}
    mid = str(msg.get("Message-ID") or "").strip()[:255]

    why = automatic_reason(msg, sender, _own_addresses())
    if why:
        res["result"] = "Skipped: " + why
        return res
    since = await _since(db)
    if since is not None:
        try:
            from email.utils import parsedate_to_datetime
            from zoneinfo import ZoneInfo
            from utils.timezone import get_app_timezone_name
            sent = parsedate_to_datetime(str(msg.get("Date")))
            if sent.tzinfo:
                sent = sent.astimezone(ZoneInfo(get_app_timezone_name())).replace(tzinfo=None)
        except Exception:   # noqa: BLE001 — no / bad Date: treat as new
            sent = None
        if sent is not None and sent < since - timedelta(minutes=10):
            res["result"] = "Skipped: older than when email-to-ticket was turned on"
            return res
    if mid and (await db.execute(select(TicketMessage.id).where(TicketMessage.email_message_id == mid).limit(1))).first():
        res["result"] = "Skipped: already handled (same Message-ID)"
        return res

    body = strip_quotes(body_text(msg))
    files = _attachments(msg)

    # Reply to one of our tickets?
    tno, how = ticket_no_from(msg)
    if tno:
        t = (await db.execute(select(Ticket).where(Ticket.ticket_id == tno))).scalar_one_or_none()
        if t is not None:
            owner = (t.requester_email or "").lower()
            if not owner:
                u = await _user_by_email(db, sender)
                owner = sender if (u is not None and u.username == t.raised_by) else ""
            if owner == sender:
                return await _add_reply(db, t, msg, raw, sender, name, body, files, mid, how, res)
            res["note"] = f"reply to ticket {tno} from a different address — new ticket"

    # New ticket — rate limit per sender.
    since = app_now() - timedelta(hours=1)
    n = (await db.execute(select(func.count(Ticket.id)).where(
        Ticket.channel == "email", func.lower(Ticket.requester_email) == sender, Ticket.raised_on >= since))).scalar() or 0
    if n >= RATE_PER_HOUR:
        res["result"] = f"Skipped: more than {RATE_PER_HOUR} new tickets in the last hour from this address"
        return res
    return await _new_ticket(db, msg, raw, sender, name, subj_raw, body, files, mid, res)


async def _new_ticket(db, msg, raw, sender, name, subj_raw, body, files, mid, res) -> dict:
    from models.ticket import Ticket, TicketAttachment, TicketMessage
    from routers.tickets import _next_ticket_id
    from models.ticket import DEFAULT_GROUP as DEFAULT_GROUP_NAME
    user = await _user_by_email(db, sender)
    notes = []
    raised_by = user.username if user is not None else None
    req_email = sender
    on_behalf = ""
    want = requestor_line(body)
    if want and want != sender:
        target = await _user_by_email(db, want)
        if user is None:
            notes.append(f"Requestor line ({want}) ignored: the sender is not a user of the app")
        elif target is None:
            notes.append(f"Requestor line ({want}) ignored: {want} is not a user of the app")
        else:
            on_behalf = f"Raised by {user.full_name or user.username} on behalf of {target.full_name or target.username}"
            raised_by, req_email = target.username, (target.email or want).lower()
    if raised_by is None:
        # Not an app user: a guest requester, shown by name (no leading "[",
        # which is kept for trade-partner tickets).
        raised_by = (" ".join((name or sender).split()).lstrip("[ ") or sender)[:50]

    tid = await _next_ticket_id(db)
    subject = clean_subject(subj_raw) or (body.strip().split("\n", 1)[0][:200] if body.strip() else "(no subject)")
    t = Ticket(ticket_id=tid, status="open", channel="email", group_name=DEFAULT_GROUP_NAME,
               raised_by=raised_by, requester_email=req_email[:150] or None,
               subject=subject[:200], feedback=(body.strip() or "(email had no text)")[:MAX_BODY])
    db.add(t)
    await db.flush()
    first = f"Received by email from {sender}"
    if on_behalf:
        first += f" — {on_behalf}"
    m = TicketMessage(ticket_id=t.id, author_type="system", author_name=None, body=first, email_message_id=mid or None)
    db.add(m)
    await db.flush()
    saved, skipped = _save_files(tid, files)
    eml = _save_eml(tid, raw)
    for nm, mime, size, path in saved + ([eml] if eml else []):
        db.add(TicketAttachment(message_id=m.id, file_name=nm, mime_type=mime, size_bytes=size, path=path))
    if not eml:
        notes.append("Full email not kept: over 20 MB")
    if skipped:
        notes.append("Attachments not added: " + "; ".join(skipped))
    for n in notes:
        db.add(TicketMessage(ticket_id=t.id, author_type="system", body=n[:1000]))
    await db.commit()
    res.update(result=f"Ticket {tid} created" + (f" ({on_behalf})" if on_behalf else ""), ticket=tid)
    await _alert_agents(db, t, f"New Ticket {tid} (email)",
                        f"{name or sender} emailed: {subject}")
    await _acknowledge(t, sender, name, on_behalf_sender=(sender if on_behalf else ""))
    return res


async def _add_reply(db, t, msg, raw, sender, name, body, files, mid, how, res) -> dict:
    from types import SimpleNamespace
    from models.ticket import TicketAttachment, TicketMessage
    from services.ticket_board import set_status, add_event
    m = TicketMessage(ticket_id=t.id, author_type="requester", author_name=(name or sender)[:100],
                      body=(body.strip() or "(email had no new text)")[:MAX_BODY], email_message_id=mid or None)
    db.add(m)
    await db.flush()
    saved, skipped = _save_files(t.ticket_id, files)
    eml = _save_eml(t.ticket_id, raw)
    for nm, mime, size, path in saved + ([eml] if eml else []):
        db.add(TicketAttachment(message_id=m.id, file_name=nm, mime_type=mime, size_bytes=size, path=path))
    who = SimpleNamespace(username=None, full_name=f"{name or sender} (email)")
    if skipped:
        add_event(db, t, who, "Attachments not added: " + "; ".join(skipped)[:900])
    if t.status in ("pending", "solved", "hold"):
        set_status(db, t, "open", who)
        add_event(db, t, who, "Reopened by an email reply")
    t.updated_at = app_now()
    await db.commit()
    res.update(result=f"Added to ticket {t.ticket_id} (matched by {how})", ticket=t.ticket_id)
    preview = body.strip()[:300]
    await _alert_agents(db, t, f"Requester replied on ticket {t.ticket_id} (email)",
                        f"{name or sender}: {preview}", only_assignee=True)
    return res


async def _alert_agents(db, t, title: str, message: str, only_assignee: bool = False) -> None:
    """Same alert as a ticket raised in the app: the assignee, else every admin."""
    try:
        from models.user import User, UserRole
        from services.notifications import create_notification
        if only_assignee and t.assignee:
            ids = (await db.execute(select(User.id).where(User.username == t.assignee, User.status == True))).scalars().all()  # noqa: E712
        else:
            ids = (await db.execute(select(User.id).where(User.role == UserRole.admin, User.status == True))).scalars().all()  # noqa: E712
        for uid in ids:
            await create_notification(db, user_id=uid, title=title[:200], message=message[:500],
                                      notification_type="alert", copies=False)
    except Exception:   # noqa: BLE001 — an alert never fails the email handling
        await db.rollback()


def ticket_headers(ticket_no: str, auto: bool = False) -> dict:
    """Headers for every email about a ticket: Message-ID carrying the ticket
    number (replies find it in In-Reply-To / References), Reply-To = support
    inbox, and the automatic-reply marks on acknowledgements."""
    h = {"Message-ID": f"<ticket-{ticket_no}-{secrets.token_hex(6)}@{{domain}}>",
         "X-OxyPC-Ticket": ticket_no}
    addr = support_address()
    if addr:
        h["Reply-To"] = addr
    if auto:
        h["Auto-Submitted"] = "auto-replied"
        h["X-Auto-Response-Suppress"] = "All"
    return h


async def _acknowledge(t, to: str, name: str, on_behalf_sender: str = "") -> None:
    """'Ticket <no> received: <subject>' to the requester (and a short note to
    the sender when raised on someone's behalf). Never fails the ticket."""
    from services import email_notify as en
    if not en.is_configured():
        return
    subj = t.subject or "your request"
    targets = [((t.requester_email or to), f"Ticket {t.ticket_id} received: {subj}",
                f"Thank you. We have received your request and created ticket {t.ticket_id}. "
                "Reply to this email to add more details.")]
    if on_behalf_sender and on_behalf_sender != (t.requester_email or "").lower():
        targets.append((on_behalf_sender, f"Ticket {t.ticket_id} raised: {subj}",
                        f"Ticket {t.ticket_id} was raised on behalf of {t.requester_email}. They have been told."))
    for addr, title, text_ in targets:
        try:
            await en.send_now([addr], title, text_, {"Ticket": t.ticket_id, "Subject": subj},
                              headers=ticket_headers(t.ticket_id, auto=True))
        except Exception as e:   # noqa: BLE001
            log.warning("Ticket %s acknowledgement to %s failed: %s", t.ticket_id, addr, e)


# ── mailbox access ──────────────────────────────────────────────────────────

class InboxError(Exception):
    pass


def _login_password(cfg: dict) -> str:
    """Gmail App Passwords are shown as "abcd efgh ijkl mnop"; Gmail's IMAP
    rejects them with the spaces (imaplib sends the password quoted, spaces
    and all) — "Invalid credentials". App Passwords never contain spaces, so
    for Gmail every space (also a copied non-breaking one) is dropped
    (2026-12-18, Pankaj: both codes failed)."""
    pw = cfg["password"] or ""
    if (cfg["host"] or "").lower().endswith(("gmail.com", "googlemail.com")):
        pw = "".join(pw.split())
    return pw


def _imap_fetch(cfg: dict, since=None) -> list:
    """[(uid, raw bytes)] unseen messages (not yet marked Seen) — only those
    received since the switch went on (2026-12-18: an old backlog of unread
    bounces kept new mail waiting), newest first."""
    try:
        if cfg["ssl"]:
            box = imaplib.IMAP4_SSL(cfg["host"], cfg["port"], ssl_context=ssl.create_default_context(), timeout=30)
        else:
            box = imaplib.IMAP4(cfg["host"], cfg["port"], timeout=30)
            box.starttls(ssl_context=ssl.create_default_context())
        box.login(cfg["user"], _login_password(cfg))
    except (imaplib.IMAP4.error, OSError, ssl.SSLError) as e:
        raise InboxError(f"Could not sign in to {cfg['host']}: {e}") from e
    try:
        typ, _ = box.select(cfg["folder"])
        if typ != "OK":
            raise InboxError(f"Folder {cfg['folder']} not found")
        crit = ["UNSEEN"]
        if since is not None:
            crit += ["SINCE", since.strftime("%d-%b-%Y")]      # whole day: the Date check trims the rest
        typ, data = box.uid("search", None, *crit)
        uids = list(reversed((data[0] or b"").split()))[:MAX_PER_CHECK] if typ == "OK" else []
        out = []
        for uid in uids:
            typ, parts = box.uid("fetch", uid, "(BODY.PEEK[])")    # PEEK: stays unread until handled
            raw = next((p[1] for p in parts or [] if isinstance(p, tuple)), None)
            if raw:
                out.append((uid.decode(), raw))
        return out
    finally:
        try:
            box.logout()
        except Exception:   # noqa: BLE001
            pass


def _imap_mark_seen(cfg: dict, uids: list) -> None:
    if not uids:
        return
    box = imaplib.IMAP4_SSL(cfg["host"], cfg["port"], ssl_context=ssl.create_default_context(), timeout=30) \
        if cfg["ssl"] else imaplib.IMAP4(cfg["host"], cfg["port"], timeout=30)
    try:
        if not cfg["ssl"]:
            box.starttls(ssl_context=ssl.create_default_context())
        box.login(cfg["user"], _login_password(cfg))
        box.select(cfg["folder"])
        box.uid("store", ",".join(uids), "+FLAGS", "(\\Seen)")
    finally:
        try:
            box.logout()
        except Exception:   # noqa: BLE001
            pass


GRAPH = "https://graph.microsoft.com/v1.0/users/{box}"


def _graph_token() -> str:
    from services import email_graph, email_notify as en
    try:
        return email_graph._token(en.settings())
    except Exception as e:   # noqa: BLE001
        raise InboxError(f"Microsoft 365 sign-in failed: {e}") from e


def _graph_fetch(cfg: dict, since=None) -> list:
    import httpx
    tok = _graph_token()
    base = GRAPH.format(box=cfg["address"])
    folder = "inbox" if cfg["folder"].upper() == "INBOX" else cfg["folder"]
    with httpx.Client(timeout=30, headers={"Authorization": f"Bearer {tok}"}) as c:
        flt = "isRead eq false"
        if since is not None:
            from zoneinfo import ZoneInfo
            from utils.timezone import get_app_timezone_name
            utc = since.replace(tzinfo=ZoneInfo(get_app_timezone_name())).astimezone(ZoneInfo("UTC"))
            flt += f" and receivedDateTime ge {utc.strftime('%Y-%m-%dT%H:%M:%SZ')}"
        r = c.get(f"{base}/mailFolders/{folder}/messages",
                  params={"$filter": flt, "$top": str(MAX_PER_CHECK), "$select": "id",
                          "$orderby": "receivedDateTime desc"})
        if r.status_code != 200:
            raise InboxError(f"Microsoft 365 mailbox read failed ({r.status_code}): {r.text[:300]}"
                             + (" — give the app the Mail.ReadWrite permission on this mailbox" if r.status_code in (401, 403) else ""))
        out = []
        for it in r.json().get("value", [])[:MAX_PER_CHECK]:
            rr = c.get(f"{base}/messages/{it['id']}/$value")
            if rr.status_code == 200:
                out.append((it["id"], rr.content))
        return out


def _graph_mark_seen(cfg: dict, ids: list) -> None:
    import httpx
    if not ids:
        return
    tok = _graph_token()
    base = GRAPH.format(box=cfg["address"])
    with httpx.Client(timeout=30, headers={"Authorization": f"Bearer {tok}"}) as c:
        for i in ids:
            c.patch(f"{base}/messages/{i}", json={"isRead": True})


# ── one check ───────────────────────────────────────────────────────────────

async def check_now(source: str = "timer") -> dict:
    """Read the mailbox once. Returns {"ok", "error", "results", "at", "busy"}.
    Saves the outcome for the Email tab (last check time, error, results)."""
    from database import AsyncSessionLocal
    cfg = settings()
    out = {"ok": False, "error": "", "results": [], "at": app_now().strftime("%Y-%m-%d %H:%M:%S"),
           "busy": False, "source": source}
    if not ready(cfg):
        out["error"] = "Incoming email is not set up"
        return out
    from config import STAGING
    if STAGING:
        # Only one server may read the support mailbox, or both would take
        # the same emails (each marks them read). Production reads it.
        out["error"] = "This is the staging server: it never reads the support mailbox (OXYPC_STAGING=1)."
        return out
    async with AsyncSessionLocal() as db:
        got = (await db.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_ID})).scalar()
        if not got:
            out.update(busy=True, error="A check is already running — try again in a minute")
            return out
        try:
            if await _since(db) is None:
                # Turned on before this guard existed: start counting from now.
                await mark_turned_on(db)
                await db.commit()
            try:
                fetch, mark = (_graph_fetch, _graph_mark_seen) if cfg["method"] == "graph" else (_imap_fetch, _imap_mark_seen)
                items = await asyncio.to_thread(fetch, cfg, await _since(db))
            except InboxError as e:
                out["error"] = str(e)
                items = []
            except Exception as e:   # noqa: BLE001
                out["error"] = f"{type(e).__name__}: {e}"[:400]
                items = []
            done = []
            for key, raw in items:
                try:
                    r = await handle(db, raw)
                except Exception as e:   # noqa: BLE001 — one bad email never stops the rest
                    await db.rollback()
                    log.exception("Email to ticket failed")
                    r = {"from": "?", "subject": "", "result": f"Error: {type(e).__name__}: {e}"[:300], "ticket": ""}
                out["results"].append(r)
                done.append(key)            # handled (or deliberately skipped): never again
            if done:
                try:
                    await asyncio.to_thread(mark, cfg, done)
                except Exception as e:   # noqa: BLE001 — Message-ID check still stops repeats
                    out["error"] = (out["error"] + " · " if out["error"] else "") + f"Could not mark as read: {e}"[:200]
            out["ok"] = not out["error"]
            await _save_status(db, out)
        finally:
            await db.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_ID})
            await db.commit()
    return out


async def _save_status(db, out: dict) -> None:
    from models.settings import AppSetting
    keep = {k: out[k] for k in ("ok", "error", "at", "source")}
    keep["results"] = out["results"][:50]
    row = (await db.execute(select(AppSetting).where(AppSetting.key == STATUS_KEY))).scalar_one_or_none()
    val = json.dumps(keep, default=str)
    if row is None:
        db.add(AppSetting(key=STATUS_KEY, value=val, description="Incoming email: last check"))
    else:
        row.value = val
    await db.commit()


async def _since(db):
    """When email-to-ticket was turned on (2026-12-18): emails sent before it
    are old mail in the inbox, not new requests — skipped (and marked read)."""
    from datetime import datetime
    from models.settings import AppSetting
    row = (await db.execute(select(AppSetting).where(AppSetting.key == SINCE_KEY))).scalar_one_or_none()
    try:
        return datetime.fromisoformat(row.value) if row and row.value else None
    except ValueError:
        return None


async def mark_turned_on(db, when=None) -> None:
    """Called when the switch goes from off to on."""
    from models.settings import AppSetting
    v = (when or app_now()).replace(microsecond=0).isoformat()
    row = (await db.execute(select(AppSetting).where(AppSetting.key == SINCE_KEY))).scalar_one_or_none()
    if row is None:
        db.add(AppSetting(key=SINCE_KEY, value=v, description="Incoming email: turned on at (older mail skipped)"))
    else:
        row.value = v


async def last_status(db) -> dict:
    from models.settings import AppSetting
    row = (await db.execute(select(AppSetting).where(AppSetting.key == STATUS_KEY))).scalar_one_or_none()
    try:
        return json.loads(row.value) if row and row.value else {}
    except ValueError:
        return {}


async def scheduler_loop() -> None:
    """Every N minutes (Email tab setting) while incoming email is on."""
    from config import STAGING
    await asyncio.sleep(60)
    while True:
        cfg = settings()
        try:
            if cfg["enabled"] and ready(cfg) and not STAGING:
                await check_now("timer")
        except Exception:   # noqa: BLE001
            log.exception("Incoming email check failed")
        await asyncio.sleep(cfg["interval"] * 60)
