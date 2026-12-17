"""Email notifications (2026-11-09, Pankaj).

Every personal in-app notification is also emailed to that user's email
(User.email). That includes the copies for the user who did the action and
the recipient's Report To manager (services/notifications.py). Broadcasts
(user_id None) stay in-app only — they would email every user each time.
One company mailbox sends all of it. Its login is a one-time setup on the
server in .env (never stored in the database):

    OXYPC_SMTP_HOST      e.g. smtp.gmail.com / smtp.office365.com
    OXYPC_SMTP_PORT      587 (STARTTLS, default) or 465 (SSL)
    OXYPC_SMTP_USER      the mailbox, e.g. erp@oxypc.in
    OXYPC_SMTP_PASSWORD  its password / app password
    OXYPC_SMTP_FROM      optional "OxyPC ERP <erp@oxypc.in>" (default: USER)
    OXYPC_SMTP_SECURITY  optional starttls (default) | ssl | none
    OXYPC_SMTP_REPLY_TO  optional address that gets the replies, e.g. info@oxypc.com
                         (2026-11-24: the email still comes From the mailbox)
    OXYPC_PUBLIC_URL     optional link in the email, e.g. http://192.168.1.100:8000

Microsoft 365 without a password (2026-11-24): OXYPC_SMTP_METHOD="graph"
sends through Microsoft Graph (services/email_graph.py) instead of SMTP, with
    OXYPC_SMTP_TENANT_ID, OXYPC_SMTP_CLIENT_ID, OXYPC_SMTP_CLIENT_SECRET
from the app the Microsoft 365 admin registered (Mail.Send), and
OXYPC_SMTP_FROM = the mailbox it sends as. HOST / PORT / USER / PASSWORD are
not used then. No OTP, not affected by Microsoft ending SMTP password sign-in.

Backup mailbox (optional, 2026-11-09): the same six settings with SMTP2 —
OXYPC_SMTP2_HOST, OXYPC_SMTP2_PORT, OXYPC_SMTP2_USER, OXYPC_SMTP2_PASSWORD,
OXYPC_SMTP2_FROM, OXYPC_SMTP2_SECURITY. When the main mailbox fails to send
(server down, password changed, sending limit reached), the same emails go
out through the backup instead. Either mailbox can be Google or Microsoft;
any one mailbox can send to any address.

How it hooks in: SQLAlchemy events on the Notification model collect new rows
while a session is open, and after that session COMMITS the emails are sent
in a background task (smtplib in a worker thread), so a page never waits on
the mail server and a rolled-back notification is never emailed. When SMTP is
not configured nothing is sent and nothing fails. Send errors are logged and
never reach the user's request.
"""
from services import system_colors as _sc   # e-mail colours = System Colors, light values (2026-12-13)
import asyncio
import re
import logging
import os
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr
from html import escape

from sqlalchemy import event, select
from sqlalchemy.orm import Session

log = logging.getLogger("oxypc.email")

BCC_BATCH = 50
_pending_tasks: set = set()   # keep strong refs to running send tasks


def settings(prefix: str = "OXYPC_SMTP") -> dict:
    """SMTP settings from the environment (read each time, so a restart after
    editing .env is all that is needed). prefix OXYPC_SMTP = main mailbox,
    OXYPC_SMTP2 = backup mailbox."""
    g = lambda k: os.environ.get(f"{prefix}_{k}") or ""  # noqa: E731
    port_raw = g("PORT").strip()
    security = g("SECURITY").strip().lower()
    port = int(port_raw) if port_raw.isdigit() else (465 if security == "ssl" else 587)
    if not security:
        security = "ssl" if port == 465 else "starttls"
    user = g("USER").strip()
    method = g("METHOD").strip().lower()
    return {
        "method": "graph" if method == "graph" else "smtp",
        "tenant_id": g("TENANT_ID").strip(),
        "client_id": g("CLIENT_ID").strip(),
        "client_secret": g("CLIENT_SECRET"),
        "host": g("HOST").strip(),
        "port": port,
        "user": user,
        "password": g("PASSWORD"),
        "from": g("FROM").strip() or user,
        "security": security if security in ("starttls", "ssl", "none") else "starttls",
        "reply_to": g("REPLY_TO").strip(),
        "public_url": (os.environ.get("OXYPC_PUBLIC_URL") or "").strip().rstrip("/"),
    }


def backup_settings() -> dict:
    return settings("OXYPC_SMTP2")


def _ready(cfg: dict) -> bool:
    if cfg.get("method") == "graph":
        return bool(cfg["tenant_id"] and cfg["client_id"] and cfg["client_secret"] and parseaddr(cfg["from"])[1])
    return bool(cfg["host"] and cfg["from"])


def is_configured(cfg: dict | None = None) -> bool:
    """True when the main or the backup mailbox is set up (or, with cfg
    given, when that one mailbox is)."""
    if cfg is not None:
        return _ready(cfg)
    return _ready(settings()) or _ready(backup_settings())


def _boxes() -> list:
    """Mailboxes to try, in order: main, then backup."""
    return [c for c in (settings(), backup_settings()) if _ready(c)]


def _send_with_fallback(build) -> str:
    """Build and send with the main mailbox; if that fails, with the backup.
    build(cfg) -> list of messages (the From differs per mailbox). Returns
    which mailbox sent; raises the last error when every mailbox fails."""
    last = None
    for name, cfg in zip(("main", "backup"), (settings(), backup_settings())):
        if not _ready(cfg):
            continue
        try:
            _send_sync(cfg, build(cfg))
            return name
        except Exception as e:   # try the next mailbox
            last = e
            log.warning("Email via %s mailbox failed: %s", name, e)
    if last:
        raise last
    raise RuntimeError("No mailbox is set up.")


def _build(cfg: dict, to: list, bcc: list, title: str, message: str, details: dict, links: list | None = None) -> EmailMessage:
    msg = EmailMessage()
    name, addr = parseaddr(cfg["from"])
    msg["From"] = formataddr((name or _brand_short() + " ERP", addr or cfg["from"]))
    if to:
        msg["To"] = ", ".join(to)
    else:
        msg["To"] = formataddr((name or _brand_short() + " ERP", addr or cfg["from"]))  # broadcast: recipients in BCC
    if bcc:
        msg["Bcc"] = ", ".join(bcc)
    if cfg.get("reply_to"):
        msg["Reply-To"] = cfg["reply_to"]
    msg["Subject"] = f"[{_brand_short()}] {title}"
    # Date + Message-ID (2026-11-30): without them Gmail and many mail servers
    # silently drop or junk the email even though the SMTP server accepted it.
    msg["Date"] = formatdate(localtime=True)
    _dom = (addr or cfg["from"]).rpartition("@")[2].strip(" >") or None
    msg["Message-ID"] = make_msgid(domain=_dom)
    rows =[(k, v) for k, v in details.items() if v]
    text = [message, ""] + [f"{k}: {v}" for k, v in rows]
    # Shortcut links, all on one line (2026-12-13, Pankaj): the application, then
    # the ticket / tag this alert is about (links = [(label, path)]).
    base = (cfg.get("public_url") or "").rstrip("/")
    all_links = ([(f"Open {_brand_short()}", base)] + [(lbl, base + path) for lbl, path in (links or [])]) if base else []
    if all_links:
        text += ["", "  |  ".join(f"{lbl}: {url}" for lbl, url in all_links)]
    logo = None
    try:
        from services import whitelabel as _wl_logo
        logo = _wl_logo.email_logo()
    except Exception:   # noqa: BLE001 — no logo is fine
        logo = None
    foot_text, foot_html = _footer(cfg, with_logo=bool(logo))
    text += ["", "--"] + foot_text
    msg.set_content("\n".join(text))
    html_rows = "".join(
        f'<tr><td style="padding:2px 12px 2px 0;color:{_sc.value("secondary")}">{escape(k)}</td>'
        f'<td style="padding:2px 0"><b>{escape(str(v))}</b></td></tr>' for k, v in rows)
    link = ('<p style="margin:14px 0 0;white-space:nowrap">' + '<span style="color:#9aa3ad">&nbsp;&nbsp;|&nbsp;&nbsp;</span>'.join(
                f'<a href="{escape(url)}" style="color:{_sc.value("navy")};font-weight:600">{escape(lbl)}</a>' for lbl, url in all_links)
            + '</p>') if all_links else ""
    msg.add_alternative(
        f'<div style="font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:{_sc.value("text")};max-width:680px">'
        f'<div style="padding:4px 2px 26px">'
        f'<h3 style="color:{_sc.value("navy")};margin:0 0 8px">{escape(title)}</h3>'
        f'<p style="margin:0 0 10px;white-space:pre-line">{escape(message)}</p>'
        f'{"<table>" + html_rows + "</table>" if html_rows else ""}{link}</div>'
        f'{foot_html}</div>',
        subtype="html")
    if logo:
        # the logo travels inside the e-mail (no outside link), so it shows even
        # where the server address is not reachable from the reader's mail program
        try:
            msg.get_payload()[1].add_related(logo[0], maintype="image", subtype=logo[1], cid=f"<{_LOGO_CID}>",
                                             filename=f"logo.{'jpg' if logo[1] == 'jpeg' else 'png'}", disposition="inline")
        except Exception as e:   # noqa: BLE001
            log.warning("E-mail logo not attached: %s", e)
    return msg


_LOGO_CID = "brandlogo"


def _footer(cfg: dict, with_logo: bool = False):
    """One footer for every e-mail the application sends (2026-12-13, Pankaj): to the
    user, to the administrator / manager copies and the test e-mail. The brand logo
    and the product name (White-label Settings -> Brand), then the company's address
    and contacts; lines with nothing saved are left out. Returns (plain-text lines, html)."""
    try:
        from services import whitelabel as _wl
        c = _wl.current()
    except Exception:   # noqa: BLE001 — a footer must never stop an e-mail
        c = {}
    company = (c.get("company_name") or "").strip()
    product = (c.get("product_name") or c.get("app_name") or _brand_short() + " ERP").strip()
    contact = [x for x in ((c.get("company_phone") or "").strip(), (c.get("company_email") or "").strip(),
                           (c.get("company_website") or "").strip()) if x]
    address = " ".join((c.get("company_address") or "").split())
    # No "Need help? Reply to…" sentence (2026-12-13, Pankaj): replies still go to the Reply to addresses.
    # Order (2026-12-13, Pankaj): logo + product name and contacts, then the
    # "automatic message" line, then the confidentiality line right under it.
    lines = [product]
    if address:
        lines.append(address)
    if contact:
        lines.append(" | ".join(contact))
    lines += ["", f"This is an automatic message from {product}."]
    lines += ["This e-mail and its contents are meant only for the person it is addressed to. "
                  "If it reached you by mistake, please delete it and let the sender know."]
    # Layout (2026-12-13, Pankaj): a white block with the brand logo + product name, the
    # company address, then the contacts in bold; under it a light band with the two notes.
    muted, ink, line = _sc.value("secondary"), _sc.value("text"), "#dfe5ec"
    font = "font-family:Segoe UI,Arial,sans-serif"
    html = (f'<table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="border:1px solid {line};border-collapse:separate;border-radius:8px;overflow:hidden">'
            f'<tr><td bgcolor="#ffffff" style="background:#ffffff;padding:22px 24px 20px;{font}">'
            '<table role="presentation" cellpadding="0" cellspacing="0"><tr>'
            + (f'<td style="padding-right:12px;vertical-align:middle"><img src="cid:{_LOGO_CID}" alt="" height="44" '
               f'style="display:block;height:44px;width:auto;max-width:170px;border:0"></td>' if with_logo else "")
            + f'<td style="vertical-align:middle;{font};font-size:16px;font-weight:700;color:{ink}">{escape(product)}</td>'
            '</tr></table>'
            + (f'<div style="margin-top:14px;{font};font-size:13px;line-height:1.5;color:{muted};max-width:420px">{escape(address)}</div>' if address else "")
            + (f'<div style="margin-top:12px;{font};font-size:13px;line-height:1.5;font-weight:700;color:{ink}">{escape("  |  ".join(contact))}</div>' if contact else "")
            + '</td></tr>'
            f'<tr><td bgcolor="#e2e8f0" style="background:#e2e8f0;padding:14px 24px;{font};font-size:12px;line-height:1.6;color:{ink}">'
            f'<div>This is an automatic message from <b>{escape(product)}</b>.</div>'
            '<div>This e-mail and its contents are meant only for the person it is addressed to. '
            'If it reached you by mistake, please delete it and let the sender know.</div>'
            '</td></tr></table>')
    return lines, html


def _send_sync(cfg: dict, messages: list) -> None:
    """Blocking send of several messages over one SMTP connection."""
    if not messages:
        return
    if cfg.get("method") == "graph":
        from services import email_graph
        email_graph.send({**cfg, "sender": parseaddr(cfg["from"])[1]}, messages)
        return
    timeout = 20
    if cfg["security"] == "ssl":
        server = smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=timeout,
                                  context=ssl.create_default_context())
    else:
        server = smtplib.SMTP(cfg["host"], cfg["port"], timeout=timeout)
    try:
        server.ehlo()
        if cfg["security"] == "starttls":
            server.starttls(context=ssl.create_default_context())
            server.ehlo()
        if cfg["user"] and cfg["password"]:
            server.login(cfg["user"], cfg["password"])
        for m in messages:
            server.send_message(m)
    finally:
        try:
            server.quit()
        except Exception:
            pass


# ── Plain-words errors for the admin (2026-11-24) ────────────────────────────
_FRIENDLY = (
    # Microsoft 365 SMTP
    (("5.7.139", "smtpclientauthentication is disabled"),
     "Microsoft 365 blocked the sign-in: the admin must turn on \"Authenticated SMTP\" for this mailbox "
     "(admin.microsoft.com → Users → the mailbox → Mail → Manage email apps) and allow it without MFA, "
     "or use the Microsoft 365 (Graph) method instead."),
    (("5.7.3", "535", "authentication unsuccessful", "username and password not accepted", "badcredentials"),
     "Wrong mailbox name or password. For Gmail use a 16-letter App Password, not the normal password."),
    (("5.7.60", "sendasdenied", "send as"),
     "The Sent from address is not the signed-in mailbox. Make Sent from the same as the mailbox (login)."),
    (("wrong version number", "ssl", "certificate", "tls"),
     "The Security setting does not match the port: 587 = STARTTLS, 465 = SSL."),
    (("timed out", "timeout", "etimedout", "connection refused", "econnrefused", "name or service not known",
      "nodename nor servname", "getaddrinfo", "enotfound", "network is unreachable"),
     "Could not reach the mail server: check the server name and port, or the server's outgoing internet/port."),
    # Microsoft Graph
    (("aadsts7000215", "aadsts7000222", "invalid client secret", "client secret keys", "expired"),
     "The Client Secret is wrong or has expired: ask the admin for a new one (App registrations → Certificates & secrets)."),
    (("aadsts700016", "application with identifier"),
     "The Client ID is wrong, or the app is not in this Microsoft 365 tenant."),
    (("aadsts90002", "aadsts900023", "tenant"),
     "The Tenant ID is wrong."),
    (("erroraccessdenied", "access is denied", "403"),
     "Microsoft refused to send: the app needs the Mail.Send permission with admin consent, and (if the admin "
     "limited it) this Sent from mailbox must be in its allowed group."),
    (("errorinvaliduser", "mailboxnotenabledforrestapi", "resourcenotfound", "404"),
     "The Sent from mailbox was not found in Microsoft 365: check the address."),
)


def friendly(err) -> str:
    """One plain sentence for a send error, followed by the server's own text."""
    raw = str(err) or type(err).__name__
    low = raw.lower()
    for keys, words in _FRIENDLY:
        if any(k in low for k in keys):
            return f"{words} (Server said: {raw[:160]})"
    return raw


async def send_now(to: list, title: str, message: str, details: dict | None = None,
                   box: str = "main", headers: dict | None = None) -> str:
    """Send one email right away (the admin "Send test email"). box: "main"
    or "backup" tests that one mailbox. Raises on failure so the caller can
    show the error; returns the mailbox used."""
    from config import STAGING
    if STAGING:   # 2026-11-30: staging holds a copy of real staff emails — never mail them
        raise RuntimeError("This is the staging server: it never sends emails (OXYPC_STAGING=1).")
    cfg = backup_settings() if box == "backup" else settings()
    if not _ready(cfg):
        raise RuntimeError(f"The {box} mailbox is not set up on the server.")
    msg = _build(cfg, to, [], title, message, details or {})
    _set_headers(msg, cfg, headers)
    await asyncio.to_thread(_send_sync, cfg, [msg])
    return box


def _set_headers(msg: EmailMessage, cfg: dict, headers: dict | None) -> None:
    """Extra headers for ticket emails (2026-12-17, email-to-ticket):
    Reply-To = the support inbox, Message-ID carrying the ticket number,
    Auto-Submitted on automatic replies. "{domain}" in a value = the sending
    domain. A value of None removes the header."""
    if not headers:
        return
    dom = (parseaddr(cfg.get("from") or "")[1].rpartition("@")[2] or "localhost").strip(" >")
    for k, v in headers.items():
        if k in msg:
            del msg[k]
        if v is not None:
            msg[k] = str(v).replace("{domain}", dom)


async def _deliver(items: list) -> None:
    """Background task: look up recipients and send. Never raises."""
    from config import STAGING
    if STAGING:   # 2026-11-30: the staging server never emails staff
        return
    try:
        if not _boxes():
            return
        from database import AsyncSessionLocal
        from models.user import User
        async with AsyncSessionLocal() as db:
            ids = {i["user_id"] for i in items if i["user_id"]}
            by_id = {}
            if ids:
                by_id = {u.id: u for u in (await db.execute(
                    select(User).where(User.id.in_(ids)))).scalars().all()}
            everyone = []
            if any(i["user_id"] is None for i in items):
                everyone = [u.email.strip() for u in (await db.execute(
                    select(User).where(User.status == True, User.email.isnot(None))  # noqa: E712
                )).scalars().all() if u.email and "@" in u.email]
        def build(cfg):
            return _messages(cfg, items, by_id, everyone)
        if items:
            await asyncio.to_thread(_send_with_fallback, build)
    except Exception as e:   # mail problems must never break the app
        log.warning("Email notification not sent: %s", e)


_TICKET_RX = re.compile(r"ticket\s+#?(\d{6,})", re.I)


def _links_for(item: dict, user) -> list:
    """Shortcut links for one alert e-mail: the ticket it names, or its tag.
    The ticket link opens the conversation where this reader can answer:
    the Ticket Board for an admin, Tickets Raised (reply box) for everyone else."""
    out = []
    try:
        m = _TICKET_RX.search(f"{item.get('title') or ''} {item.get('message') or ''}")
        if m:
            tid = m.group(1)
            role = getattr(getattr(user, "role", None), "value", getattr(user, "role", ""))
            out.append((f"Open ticket {tid}", f"/ticket-board/{tid}" if str(role) == "admin" else f"/tickets?open_ticket={tid}"))
        if item.get("barcode"):
            from urllib.parse import quote
            out.append((f"Open tag {item['barcode']}", "/devices/" + quote(str(item["barcode"]), safe="")))
    except Exception:   # noqa: BLE001 — links are a convenience only
        pass
    return out


def _messages(cfg: dict, items: list, by_id: dict, everyone: list) -> list:
    """The emails for these notification rows, From this mailbox."""
    messages = []
    for i in items:
        details = {"Tag": i.get("barcode"), "Brand": i.get("brand"),
                   "Model": i.get("model"), "Stage": i.get("stage")}
        if i["user_id"]:
            u = by_id.get(i["user_id"])
            if not u or not u.status or not u.email or "@" not in u.email:
                continue
            messages.append(_build(cfg, [u.email.strip()], [], i["title"], i["message"], details, _links_for(i, u)))
        else:
            for k in range(0, len(everyone), BCC_BATCH):
                messages.append(_build(cfg, [], everyone[k:k + BCC_BATCH], i["title"], i["message"], details))
    return messages


# ── Hook: new Notification rows -> email after commit ────────────────────────
_KEY = "oxypc_email_notifs"


def _collect(session, flush_context, instances=None):
    """Copy each new Notification's fields now — after the commit the rows
    may be expired, and reloading them there is not allowed."""
    from models.notification import Notification
    for o in session.new:
        if isinstance(o, Notification):
            session.info.setdefault(_KEY, []).append({
                "user_id": o.user_id, "title": o.title or "", "message": o.message or "",
                "barcode": o.barcode, "brand": o.brand, "model": o.model, "stage": o.stage})


def _after_commit(session):
    items = [i for i in (session.info.pop(_KEY, None) or []) if i["user_id"]]   # personal only
    if not items or not is_configured():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return   # no event loop (scripts / tests): skip quietly
    task = loop.create_task(_deliver(items))
    _pending_tasks.add(task)
    task.add_done_callback(_pending_tasks.discard)


def _after_rollback(session, *args):
    session.info.pop(_KEY, None)


_installed = False


def install() -> None:
    """Register the session hooks once (called from main.py at startup)."""
    global _installed
    if _installed:
        return
    event.listen(Session, "before_flush", _collect)
    event.listen(Session, "after_commit", _after_commit)
    event.listen(Session, "after_soft_rollback", _after_rollback)
    _installed = True


def _brand_short() -> str:
    """This installation's short name (White-label Settings, 2026-12-12)."""
    from services import whitelabel
    return whitelabel.current()["short_name"]
