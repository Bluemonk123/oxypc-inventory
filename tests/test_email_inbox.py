"""Email to ticket (2026-12-17): services/email_inbox.py.

Pure helpers (automatic mail, quote stripping, subject, ticket number,
Requestor line) and handle() against the real database: new ticket, reply
matched by header and by subject, reply from another address -> new ticket,
on-behalf rules, rate limit, duplicate Message-ID. No mailbox and no email is
sent (no outgoing mailbox is set up under test). Cleans up what it creates.
"""
import asyncio
import os
import uuid
from email.message import EmailMessage

os.environ.setdefault("OXYPC_DB_NULLPOOL", "1")

from services import email_inbox as ei   # noqa: E402

TAG = uuid.uuid4().hex[:8]
GUEST = f"guest.{TAG}@example.org"
STAFF = f"zz_inbox_staff_{TAG}"
OTHER = f"zz_inbox_other_{TAG}"
STAFF_MAIL = f"staff.{TAG}@oxypc-test.in"
OTHER_MAIL = f"other.{TAG}@oxypc-test.in"


def _mail(frm, subject="Laptop not charging", body="Hello,\nmy laptop does not charge.\n", headers=None, files=None):
    m = EmailMessage()
    m["From"] = frm
    m["To"] = "support@oxypc-test.in"
    m["Subject"] = subject
    m["Message-ID"] = f"<{uuid.uuid4().hex}@example.org>"
    for k, v in (headers or {}).items():
        m[k] = v
    m.set_content(body)
    for name, data, mt, st in files or []:
        m.add_attachment(data, maintype=mt, subtype=st, filename=name)
    return m


# ── pure helpers ────────────────────────────────────────────────────────────

def test_automatic_mail_is_skipped():
    own = {"support@oxypc-test.in"}
    cases = [
        ({"Auto-Submitted": "auto-replied"}, "a@b.com"),
        ({"Precedence": "bulk"}, "a@b.com"),
        ({"X-Autoreply": "yes"}, "a@b.com"),
        ({"List-Id": "<news.example.org>"}, "a@b.com"),
        ({}, "mailer-daemon@example.org"),
        ({}, "noreply@example.org"),
        ({}, "no-reply@example.org"),
        ({}, "support@oxypc-test.in"),          # our own mailbox
    ]
    for hdr, frm in cases:
        assert ei.automatic_reason(_mail(frm, headers=hdr), frm, own), (hdr, frm)
    assert ei.automatic_reason(_mail("a@b.com", headers={"Auto-Submitted": "no"}), "a@b.com", own) == ""
    assert ei.automatic_reason(_mail("a@b.com", subject="Automatic reply: away"), "a@b.com", own)


def test_quote_stripping():
    gmail = "Thanks, it works now.\n\nOn Mon, 15 Dec 2026 at 10:00, Support <s@x.com> wrote:\n> old text\n> more"
    assert ei.strip_quotes(gmail) == "Thanks, it works now."
    outlook = "New info here.\n\nFrom: Support <s@x.com>\nSent: Monday\nTo: me\nSubject: Ticket\n\nold"
    assert ei.strip_quotes(outlook) == "New info here."
    orig = "Reply text\n-----Original Message-----\nold"
    assert ei.strip_quotes(orig) == "Reply text"
    assert ei.strip_quotes("> quoted only\nmine") == "mine"
    assert len(ei.strip_quotes("x" * 9000)) == 5000
    # a "From:" line inside normal text is kept
    assert "From: Delhi office" in ei.strip_quotes("Please collect it.\nFrom: Delhi office\nThanks")


def test_subject_and_ticket_number():
    assert ei.clean_subject("Re: Fwd: [EXT] AW: Screen issue") == "Screen issue"
    m = _mail("a@b.com", subject="Re: Ticket 10000123 received: Screen")
    assert ei.ticket_no_from(m) == ("10000123", "subject")
    m = _mail("a@b.com", subject="Re: Screen", headers={"In-Reply-To": "<ticket-10000456-ab12cd@oxypc.com>"})
    assert ei.ticket_no_from(m) == ("10000456", "header")
    assert ei.ticket_no_from(_mail("a@b.com", subject="Order #12")) == ("", "")


def test_requestor_line():
    assert ei.requestor_line("Hi\nRequestor - Person@Company.com\nthanks") == "person@company.com"
    assert ei.requestor_line("Requester: Ram Kumar <ram@company.com>") == "ram@company.com"
    assert ei.requestor_line("no line here") == ""


def test_html_only_email_becomes_text():
    m = EmailMessage()
    m["From"] = "a@b.com"
    m.set_content("<p>Hello <b>team</b></p><p>Line two</p>", subtype="html")
    t = ei.body_text(m)
    assert "Hello team" in t and "Line two" in t and "<" not in t


# ── against the database ────────────────────────────────────────────────────

async def _setup():
    from database import AsyncSessionLocal
    from models.user import User
    from auth.dependencies import hash_password
    async with AsyncSessionLocal() as db:
        for un, mail in ((STAFF, STAFF_MAIL), (OTHER, OTHER_MAIL)):
            db.add(User(username=un, full_name=f"ZZ {un}", password_hash=hash_password("Pw-12345"),
                        role="sales", status=True, email=mail))
        await db.commit()


async def _cleanup():
    from database import AsyncSessionLocal
    from models.ticket import Ticket
    from models.user import User
    from sqlalchemy import delete, or_, select
    async with AsyncSessionLocal() as db:
        ts = (await db.execute(select(Ticket).where(or_(
            Ticket.requester_email.in_([GUEST, STAFF_MAIL, OTHER_MAIL]),
            Ticket.raised_by.in_([STAFF, OTHER]))))).scalars().all()
        for t in ts:
            await db.delete(t)
        await db.execute(delete(User).where(User.username.in_([STAFF, OTHER])))
        await db.commit()


async def _handle(m):
    from database import AsyncSessionLocal
    async with AsyncSessionLocal() as db:
        return await ei.handle(db, bytes(m))


async def _ticket(no):
    from database import AsyncSessionLocal
    from models.ticket import Ticket, TicketMessage, TicketAttachment
    from sqlalchemy import select
    async with AsyncSessionLocal() as db:
        t = (await db.execute(select(Ticket).where(Ticket.ticket_id == no))).scalar_one()
        msgs = (await db.execute(select(TicketMessage).where(TicketMessage.ticket_id == t.id)
                                 .order_by(TicketMessage.created_at))).scalars().all()
        atts = (await db.execute(select(TicketAttachment).where(
            TicketAttachment.message_id.in_([m.id for m in msgs])))).scalars().all()
        return t, msgs, atts


async def _set_status(no, status):
    from database import AsyncSessionLocal
    from models.ticket import Ticket
    from sqlalchemy import update
    async with AsyncSessionLocal() as db:
        await db.execute(update(Ticket).where(Ticket.ticket_id == no).values(status=status))
        await db.commit()


def test_email_to_ticket_end_to_end():
    async def run():
        await _setup()
        files = []
        try:
            # new ticket from a guest, with a PDF and a blocked .exe
            pdf = b"%PDF-1.4\n%test\n" + b"0" * 50
            m = _mail(f"Guest Person <{GUEST}>", subject="Re: [EXT] Screen flickers",
                      body="The screen flickers.\n\nOn Mon, X <s@x.com> wrote:\n> old",
                      files=[("bill.pdf", pdf, "application", "pdf"), ("run.exe", b"MZ" + b"0" * 30, "application", "octet-stream")])
            r = await _handle(m)
            assert r["ticket"] and r["result"].startswith("Ticket"), r
            t, msgs, atts = await _ticket(r["ticket"])
            files += [a.path for a in atts]
            assert t.channel == "email" and t.requester_email == GUEST and t.raised_by == "Guest Person"
            assert t.subject == "Screen flickers" and t.feedback == "The screen flickers."
            assert msgs[0].body.startswith(f"Received by email from {GUEST}")
            names = sorted(a.file_name for a in atts)
            assert names == ["Full email.eml", "bill.pdf"], names
            assert any("run.exe" in (x.body or "") for x in msgs), "skipped file noted on the ticket"

            # duplicate Message-ID is skipped
            r2 = await _handle(m)
            assert "already handled" in r2["result"], r2

            # reply matched by header, reopens a solved ticket
            await _set_status(t.ticket_id, "solved")
            rep = _mail(GUEST, subject="Re: something", body="Still flickering.\n> old",
                        headers={"In-Reply-To": f"<ticket-{t.ticket_id}-abc123@oxypc-test.in>"})
            r3 = await _handle(rep)
            assert r3["ticket"] == t.ticket_id and "header" in r3["result"], r3
            t2, msgs2, atts2 = await _ticket(t.ticket_id)
            files += [a.path for a in atts2]
            assert t2.status == "open"
            assert any(x.author_type == "requester" and x.body == "Still flickering." for x in msgs2)

            # reply matched by subject
            r4 = await _handle(_mail(GUEST, subject=f"RE: Ticket {t.ticket_id} received", body="One more thing"))
            assert r4["ticket"] == t.ticket_id and "subject" in r4["result"], r4

            # reply from a different address -> a new ticket
            r5 = await _handle(_mail(OTHER_MAIL, subject=f"Re: Ticket {t.ticket_id}", body="Me too"))
            assert r5["ticket"] and r5["ticket"] != t.ticket_id, r5
            t5, _m5, a5 = await _ticket(r5["ticket"])
            files += [a.path for a in a5]
            assert t5.raised_by == OTHER                     # sender is an app user -> linked

            # Requestor line: staff sender + named user -> raised for that user
            r6 = await _handle(_mail(STAFF_MAIL, subject="Keyboard", body=f"Requestor - {OTHER_MAIL}\nkeys stuck"))
            t6, m6, a6 = await _ticket(r6["ticket"])
            files += [a.path for a in a6]
            assert t6.raised_by == OTHER and "on behalf of" in m6[0].body, (t6.raised_by, m6[0].body)

            # Requestor line from an outsider is ignored (and noted)
            r7 = await _handle(_mail(GUEST, subject="Mouse", body=f"Requestor - {OTHER_MAIL}\nmouse broken"))
            t7, m7, a7 = await _ticket(r7["ticket"])
            files += [a.path for a in a7]
            assert t7.requester_email == GUEST and t7.raised_by != OTHER
            assert any("ignored" in (x.body or "") for x in m7)

            # rate limit: 20 new tickets an hour per address
            old = ei.RATE_PER_HOUR
            ei.RATE_PER_HOUR = 3                              # guest already has 2 (Screen, Mouse)
            try:
                r8 = await _handle(_mail(GUEST, subject="Third"))
                assert r8["ticket"], r8
                r9 = await _handle(_mail(GUEST, subject="Fourth"))
                assert "Skipped" in r9["result"] and not r9["ticket"], r9
            finally:
                ei.RATE_PER_HOUR = old
            t8, _m8, a8 = await _ticket(r8["ticket"])
            files += [a.path for a in a8]

            # automatic mail never becomes a ticket
            r10 = await _handle(_mail(GUEST, subject="Out of office", headers={"Auto-Submitted": "auto-replied"}))
            assert r10["result"].startswith("Skipped") and not r10["ticket"]
        finally:
            await _cleanup()
            for p in files:                                   # files this test wrote
                try:
                    os.remove(p.lstrip("/"))
                except OSError:
                    pass

    asyncio.run(run())


def test_gmail_app_password_spaces_dropped():
    assert ei._login_password({"host": "imap.gmail.com", "password": "abcd efgh\xa0ijkl mnop"}) == "abcdefghijklmnop"
    assert ei._login_password({"host": "mail.example.com", "password": "pass word"}) == "pass word"


def test_mail_older_than_switch_on_is_skipped():
    async def run():
        from datetime import timedelta
        from email.utils import format_datetime
        from database import AsyncSessionLocal
        from models.settings import AppSetting
        from sqlalchemy import select
        from utils.timezone import app_now
        async with AsyncSessionLocal() as db:
            old = (await db.execute(select(AppSetting).where(AppSetting.key == ei.SINCE_KEY))).scalar_one_or_none()
            keep = old.value if old else None
            await ei.mark_turned_on(db)
            await db.commit()
        try:
            m = _mail(f"Old Sender <old.{TAG}@example.org>", subject="Old mail")
            del m["Date"]
            m["Date"] = format_datetime((app_now() - timedelta(days=30)).astimezone())
            r = await _handle(m)
            assert "older than" in r["result"] and not r["ticket"], r
        finally:
            async with AsyncSessionLocal() as db:
                row = (await db.execute(select(AppSetting).where(AppSetting.key == ei.SINCE_KEY))).scalar_one_or_none()
                if keep is None:
                    await db.delete(row)
                else:
                    row.value = keep
                await db.commit()
    asyncio.run(run())
