"""Ticket Board (2026-11-13, Pankaj): /ticket-board — the helpdesk view of
raised tickets. Phase 1: saved views + list, ticket screen (conversation,
properties, requester context), New ticket, public replies / internal notes
with "Submit as <status>", and the activity log. Logic: services/ticket_board.py.

Access: Permission Matrix module "ticket_board" (admin only until ticked).
Add = New ticket; Edit = reply / note / change fields.
"""
from urllib.parse import quote_plus
from services import system_colors as _sc   # tile colours follow System Colors (2026-12-13)

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select, func, or_
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_current_user, verify_csrf, require_module_perm
from database import get_db
from models.ticket import Ticket, TicketMessage, STATUSES, PRIORITIES, TYPES, GROUPS, DEFAULT_GROUP
from models.user import User
from services.audit_engine import audit
from services import ticket_board as tb
from templates_config import templates
from utils.master_data import master_options
from utils.timezone import app_now

router = APIRouter(prefix="/ticket-board", tags=["ticket-board"], dependencies=[Depends(verify_csrf)])
page_perm = require_module_perm("ticket_board")


def _groups():
    return master_options("ticket_group") or list(GROUPS)


def _back(ticket_id, msg="", ok=True):
    url = f"/ticket-board/{ticket_id}"
    if msg:
        url += ("?success=" if ok else "?error=") + quote_plus(msg)
    return RedirectResponse(url=url, status_code=302)


async def _notify(db, username, title, message, kind="info"):
    """Personal alert to a staff user (also emailed when SMTP is set). Never fails the request."""
    if not username:
        return
    try:
        uid = (await db.execute(select(User.id).where(User.username == username, User.status == True))).scalar_one_or_none()  # noqa: E712
        if uid:
            from services.notifications import create_notification
            await create_notification(db, user_id=uid, title=title, message=message, notification_type=kind)
            await db.commit()
    except Exception:
        await db.rollback()


# ── LIST ─────────────────────────────────────────────────────────────────────

async def _items(db, rows) -> list:
    """Table rows for a list of tickets: requester, assignee name, preview
    (latest reply / note, else the ticket text), priority, channel, SLA."""
    ids = [t.id for t in rows]
    last = {}
    if ids:
        sub = (select(TicketMessage.ticket_id, func.max(TicketMessage.created_at).label("m"))
               .where(TicketMessage.ticket_id.in_(ids), TicketMessage.author_type != "system")
               .group_by(TicketMessage.ticket_id).subquery())
        for m in (await db.execute(select(TicketMessage).join(
                sub, (TicketMessage.ticket_id == sub.c.ticket_id) & (TicketMessage.created_at == sub.c.m)))).scalars():
            last[m.ticket_id] = m.body or ""
    users = await tb.user_map(db, {t.raised_by for t in rows} | {t.assignee for t in rows})
    hours, now = await tb.sla_hours(db), app_now()
    items = []
    for t in rows:
        a = users.get(t.assignee)
        items.append({"t": t, "req": tb.requester_info(t, users),
                      "assignee": (a.full_name or a.username) if a else (t.assignee or ""),
                      "preview": (last.get(t.id) or t.feedback or "")[:160],
                      "priority": tb.priority_of(t), "channel": tb.channel_of(t), "sla": tb.sla_info(t, hours, now),
                      "age": tb.age_info(t, now)})
    return items


@router.get("", response_class=HTMLResponse)
async def board(request: Request, current_user: User = Depends(page_perm)):
    """All Tickets was folded into the Dashboard (2026-11-13, Pankaj): old
    links land there, keeping view / success / error."""
    qs = "&".join(f"{k}={quote_plus(v)}" for k, v in request.query_params.items()
                  if k in ("view", "success", "error") and v)
    return RedirectResponse(url="/ticket-board/dashboard" + ("?" + qs if qs else ""), status_code=302)


# ── DASHBOARD ────────────────────────────────────────────────────────────────
# Support dashboard (2026-11-13, Pankaj): one row of 5 cards — Total,
# Solved, Unsolved, Unassigned, SLA breached — one row of 3 bar charts
# (status / priority / group), then the clicked card's tickets with
# Group / Priority / Status multi-select filters.

DASH_CARDS = [
    ("total", "Total tickets", _sc.var("text", "#212529")), ("solved", "Solved", _sc.var("success", "#038153")),
    ("unsolved", "Unsolved tickets", _sc.var("primary", "#0d6efd")), ("unassigned", "Unassigned", _sc.var("secondary", "#6c757d")),
    ("breached", "SLA breached", _sc.var("danger", "#cc3340")),
]


@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard(request: Request, card: str = "", view: str = "", db: AsyncSession = Depends(get_db),
                    current_user: User = Depends(page_perm)):
    rows = (await db.execute(select(Ticket).order_by(Ticket.updated_at.desc().nullslast()))).scalars().all()
    hours, now = await tb.sla_hours(db), app_now()
    unsolved = [t for t in rows if t.status != "solved"]
    sla = {t.id: tb.sla_info(t, hours, now) for t in unsolved}
    tests = {
        "unsolved": lambda t: t.status != "solved",
        "unassigned": lambda t: t.status != "solved" and not t.assignee,
        "breached": lambda t: (sla.get(t.id) or {}).get("state") == "breach",
        "solved": lambda t: t.status == "solved",
        "total": lambda t: True,
    }
    counts = {k: sum(1 for t in rows if f(t)) for k, f in tests.items()}
    # Table: a clicked card's tickets, otherwise the Views list on its left
    # picks them, exactly like All Tickets (2026-11-13, Pankaj).
    vs = tb.views(current_user.username)
    view_counts = {vid: (await db.execute(select(func.count()).select_from(Ticket).where(cond))).scalar() or 0
                   for vid, _, cond in vs}
    if card in tests:
        chosen, table_label, view = [t for t in rows if tests[card](t)], dict((c[0], c[1]) for c in DASH_CARDS)[card], ""
    else:
        card = ""
        if not view:
            view = "mine" if view_counts.get("mine") else "all"
        cur = next((v for v in vs if v[0] == view), vs[2])
        view, table_label = cur[0], cur[1]
        chosen = (await db.execute(select(Ticket).where(cur[2]).order_by(Ticket.updated_at.desc().nullslast())
                                   .limit(2000))).scalars().all()
    items = await _items(db, list(chosen)[:2000])
    all_users = (await db.execute(select(User.username, User.full_name, User.email).where(User.status == True)  # noqa: E712
                                  .order_by(User.full_name))).all()
    total = len(rows) or 1
    by = lambda key, vals: [(v, sum(1 for t in rows if key(t) == v)) for v in vals]  # noqa: E731
    charts = {
        "status": by(lambda t: t.status, list(STATUSES)),
        "priority": by(tb.priority_of, list(PRIORITIES)),
        "group": by(lambda t: t.group_name or "—", _groups() + (["—"] if any(not t.group_name for t in rows) else [])),
    }
    return templates.TemplateResponse("ticket_board/dashboard.html", {
        "request": request, "current_user": current_user, "tb": tb, "cards": DASH_CARDS, "counts": counts,
        "card": card, "card_label": table_label, "items": items,
        "views": [(v[0], v[1]) for v in vs], "view_counts": view_counts, "view": view,
        "all_users": all_users, "PRIORITIES": PRIORITIES, "TYPES": TYPES,
        "charts": charts, "total": total, "groups": _groups(),
        "priority_opts": [(p, p.capitalize()) for p in PRIORITIES],
        "status_opts": [(s, tb.STATUS_LABEL[s]) for s in STATUSES],
    })


# ── NEW TICKET (agent) ───────────────────────────────────────────────────────

@router.post("/new")
async def new_ticket(
    request: Request,
    requester_username: str = Form(""),
    requester_name: str = Form(""),
    requester_email: str = Form(""),
    subject: str = Form(...),
    priority: str = Form("normal"),
    ticket_type: str = Form("issue"),
    group_name: str = Form(""),
    description: str = Form(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from routers.tickets import _next_ticket_id
    raised_by = ""
    if requester_username:
        u = (await db.execute(select(User).where(User.username == requester_username))).scalar_one_or_none()
        if u:
            raised_by = u.username
            requester_email = requester_email or (u.email or "")
    if not raised_by:
        raised_by = " ".join(requester_name.split()).lstrip("[ ")[:50]
    if not raised_by or not subject.strip() or not description.strip():
        return RedirectResponse(url="/ticket-board?error=" + quote_plus("Requester, subject and description are required"),
                                status_code=302)
    t = Ticket(ticket_id=await _next_ticket_id(db), raised_by=raised_by, feedback=description.strip()[:5000],
               subject=subject.strip()[:200], status="open", channel="agent",
               priority=priority if priority in PRIORITIES else "normal",
               ticket_type=ticket_type if ticket_type in TYPES else "issue",
               group_name=group_name if group_name in _groups() else DEFAULT_GROUP,
               requester_email=(requester_email or "").strip()[:150] or None)
    db.add(t)
    await db.flush()
    tb.add_event(db, t, current_user, f"Ticket created by {current_user.full_name or current_user.username}")
    await audit(db, action="TICKET_CREATED", user=current_user, table_name="tickets", record_id=str(t.id),
                new_value={"ticket_id": t.ticket_id, "subject": t.subject, "channel": "agent"}, request=request)
    await db.commit()
    return _back(t.ticket_id, f"Ticket {t.ticket_id} created")


# ── TICKET SCREEN ────────────────────────────────────────────────────────────

async def _get(db, ticket_id) -> Ticket | None:
    return (await db.execute(select(Ticket).where(Ticket.ticket_id == ticket_id))).scalar_one_or_none()


@router.get("/{ticket_id}", response_class=HTMLResponse)
async def ticket_page(request: Request, ticket_id: str, db: AsyncSession = Depends(get_db),
                      current_user: User = Depends(page_perm)):
    t = await _get(db, ticket_id)
    if not t:
        return RedirectResponse(url="/ticket-board?error=" + quote_plus(f"Ticket {ticket_id} not found"), status_code=302)
    msgs = (await db.execute(select(TicketMessage).where(TicketMessage.ticket_id == t.id)
                             .order_by(TicketMessage.created_at))).scalars().all()
    others = (await db.execute(select(Ticket).where(Ticket.raised_by == t.raised_by, Ticket.id != t.id)
                               .order_by(Ticket.raised_on.desc()).limit(200))).scalars().all()
    # Requester line in Properties (2026-11-14): all their tickets, and unsolved.
    req_total, req_unsolved = (await db.execute(select(
        func.count(), func.count().filter(Ticket.status != "solved")).where(Ticket.raised_by == t.raised_by))).one()
    users = await tb.user_map(db, {t.raised_by, t.assignee} | {m.author_username for m in msgs})
    from routers.tickets import attachment_kind
    first_files = [{"path": p, "kind": attachment_kind(p), "name": p.rsplit("/", 1)[-1]}
                   for p in (t.photo1_path, t.photo2_path) if p]
    # Files on messages (2026-12-17, email-to-ticket): email attachments and
    # the full email (.eml) under the message they came with.
    from models.ticket import TicketAttachment
    msg_files: dict = {}
    if msgs:
        for a in (await db.execute(select(TicketAttachment).where(
                TicketAttachment.message_id.in_([m.id for m in msgs])).order_by(TicketAttachment.created_at))).scalars():
            msg_files.setdefault(a.message_id, []).append(
                {"path": a.path, "name": a.file_name, "kind": attachment_kind(a.path),
                 "eml": a.path.lower().endswith(".eml")})
    return templates.TemplateResponse("ticket_board/ticket.html", {
        "request": request, "current_user": current_user, "t": t, "msgs": msgs, "others": others,
        "req_total": req_total, "req_unsolved": req_unsolved,
        "req": tb.requester_info(t, users), "users": users, "engineers": await tb.engineers(db),
        "groups": _groups(), "STATUSES": STATUSES, "PRIORITIES": PRIORITIES, "TYPES": TYPES, "tb": tb,
        "first_files": first_files, "msg_files": msg_files, "priority": tb.priority_of(t), "channel": tb.channel_of(t),
        "assignee_user": users.get(t.assignee), "sla": tb.sla_info(t, await tb.sla_hours(db)), "age": tb.age_info(t),
    })


# ── REPLY / NOTE ─────────────────────────────────────────────────────────────

@router.post("/{ticket_id}/reply")
async def reply(request: Request, ticket_id: str, body: str = Form(""), is_internal: str = Form(""),
                submit_status: str = Form(""), db: AsyncSession = Depends(get_db),
                current_user: User = Depends(get_current_user)):
    t = await _get(db, ticket_id)
    if not t:
        return RedirectResponse(url="/ticket-board", status_code=302)
    text = (body or "").strip()[:20000]
    internal = is_internal in ("1", "true", "on")
    if not text and (not submit_status or submit_status == t.status):
        return _back(ticket_id, "Write a reply or change the status", ok=False)
    me = current_user.full_name or current_user.username
    old_status = t.status
    if text:
        db.add(TicketMessage(ticket_id=t.id, author_type="user", author_username=current_user.username,
                             author_name=me, body=text, is_internal=internal))
    if not t.assignee and text:                      # replying to an unassigned ticket takes it
        t.assignee = current_user.username
        tb.add_event(db, t, current_user, f"Assigned to {me} (replied)")
    target = submit_status if submit_status in STATUSES else t.status
    tb.set_status(db, t, target, current_user)
    t.updated_at = app_now()
    await db.commit()
    # Requester alert (2026-11-16): a public reply and / or a status change.
    # Internal notes never reach the requester.
    status_changed = target != old_status
    if (text and not internal) or status_changed:
        parts = []
        if text and not internal:
            parts.append(f"{me} replied: " + (text if len(text) <= 500 else text[:497] + "..."))
        if status_changed:
            parts.append(f"Status is now {tb.STATUS_LABEL[t.status]}.")
        await tb.notify_requester(db, t, current_user,
                                  f"Reply on ticket {t.ticket_id}" if text and not internal
                                  else f"Ticket {t.ticket_id} is {tb.STATUS_LABEL[t.status]}", " ".join(parts))
    kind = "Internal note added" if internal and text else ("Reply sent" if text else "Ticket updated")
    return _back(ticket_id, f"{kind} — {tb.STATUS_LABEL[t.status]}")


# ── PROPERTIES ───────────────────────────────────────────────────────────────

FIELDS = {"assignee": "Assignee", "group_name": "Group", "ticket_type": "Type", "priority": "Priority", "subject": "Subject"}


@router.post("/{ticket_id}/update")
async def update_field(request: Request, ticket_id: str, field: str = Form(...), value: str = Form(""),
                       db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    t = await _get(db, ticket_id)
    if not t or field not in FIELDS:
        return _back(ticket_id, "Nothing to change", ok=False)
    value = (value or "").strip()
    if field == "priority" and value not in PRIORITIES:
        return _back(ticket_id, "Pick urgent, high or normal", ok=False)
    if field == "ticket_type" and value not in TYPES:
        return _back(ticket_id, "Pick a type", ok=False)
    if field == "group_name" and value not in _groups():
        return _back(ticket_id, "Pick a group", ok=False)
    users = {}
    if field == "assignee" and value:
        users = await tb.user_map(db, {value, t.assignee})
        if value not in users or value not in {e["username"] for e in await tb.engineers(db)}:
            return _back(ticket_id, "Pick an engineer", ok=False)
    if field == "subject":
        value = value[:200]
        if not value:
            return _back(ticket_id, "Subject can't be blank", ok=False)
    old = getattr(t, field) or ("normal" if field == "priority" else "")
    if old == value:
        return _back(ticket_id)
    setattr(t, field, value or None)
    label = FIELDS[field]
    if field == "assignee":
        users = users or await tb.user_map(db, {old})
        name = lambda u: (users[u].full_name or u) if u in users else (u or "Unassigned")  # noqa: E731
        tb.add_event(db, t, current_user, f"{label} changed from {name(old)} to {name(value)}" if old
                     else f"Assigned to {name(value)}")
    else:
        tb.add_event(db, t, current_user, f"{label} changed from {old or '—'} to {value}")
    await audit(db, action="TICKET_UPDATED", user=current_user, table_name="tickets", record_id=str(t.id),
                old_value={field: old}, new_value={field: value}, request=request)
    await db.commit()
    # Requester alert on any field change (2026-11-16).
    if field == "assignee":
        nm = (users[value].full_name or value) if value in users else "nobody"
        await tb.notify_requester(db, t, current_user, f"Ticket {t.ticket_id} updated",
                                  f"Your ticket is now assigned to {nm}." if value else "Your ticket is unassigned.")
    else:
        await tb.notify_requester(db, t, current_user, f"Ticket {t.ticket_id} updated",
                                  f"{label} changed from {old or '—'} to {value}.")
    if field == "assignee" and value and value != current_user.username:
        await _notify(db, value, f"Ticket {t.ticket_id} assigned to you",
                      f"{current_user.full_name or current_user.username} assigned you: {t.display_subject}")
    return _back(ticket_id, f"{label} updated")
