"""Telecaller Lead (2026-12-09, Pankaj): every lead made for dealers
(models/dealer_lead.py), one row per quotation, rows of a lead together.

Who sees what: Admin and Manager roles (any role whose name contains
"manager", e.g. sales_manager) see every lead; everyone else only the leads
of dealers assigned to them (dealers.assigned_to).

Module key "telecaller_leads" — OFF by default for every role
(models/role_permissions.py DEFAULT_DISABLED_MODULES).

Delete (2026-12-14, Pankaj): permanently deletes the ticked leads with their
quotations. Admin only for now (main.py _telecaller_lead_delete_admin_only_once
unticks it for every role); tick Telecaller Lead -> Delete in the Permission
Matrix to give it to a role later.
"""
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import require_module_perm, verify_csrf
from services.audit_engine import audit
from routers.dealers import require_sales   # Lead Detail: same access as the Dealer page
from fastapi.responses import RedirectResponse
from database import get_db
from models.dealer_lead import DealerLead, lead_state
from models.dealer_quotation import DealerQuotation
from models.dealers import Dealer, DealerCall
from models.user import User
from templates_config import templates
from utils.timezone import app_now

router = APIRouter()
MODULE = "telecaller_leads"
view_perm = require_module_perm(MODULE, "enable")
delete_perm = require_module_perm(MODULE, "delete")


def sees_all(user) -> bool:
    role = str(getattr(user.role, "value", user.role) or "").lower()
    return role == "admin" or "manager" in role


@router.get("/telecaller-leads", response_class=HTMLResponse)
async def telecaller_leads(request: Request, status: str = "", owner: str = "",
                           db: AsyncSession = Depends(get_db), current_user: User = Depends(view_perm)):
    all_ = sees_all(current_user)
    q = (select(DealerLead, Dealer).join(Dealer, Dealer.id == DealerLead.dealer_id)
         .order_by(DealerLead.created_at.desc()))
    if not all_:
        q = q.where(Dealer.assigned_to == current_user.username)
    elif owner:
        q = q.where(Dealer.assigned_to == owner)
    pairs = (await db.execute(q)).all()

    lead_ids = [l.id for l, _ in pairs]
    dealer_ids = list({d.id for _, d in pairs})
    quotes = (await db.execute(select(DealerQuotation).where(DealerQuotation.lead_id.in_(lead_ids)))).scalars().all() if lead_ids else []
    by_lead = {}
    for qt in quotes:
        by_lead.setdefault(qt.lead_id, []).append(qt)
    # latest call per dealer
    last_calls = {}
    if dealer_ids:
        sub = (select(DealerCall.dealer_id, func.max(DealerCall.call_date).label("m"))
               .where(DealerCall.dealer_id.in_(dealer_ids)).group_by(DealerCall.dealer_id).subquery())
        for c in (await db.execute(select(DealerCall).join(
                sub, (DealerCall.dealer_id == sub.c.dealer_id) & (DealerCall.call_date == sub.c.m)))).scalars().all():
            last_calls[c.dealer_id] = c
    names = {u: (n or u) for u, n in (await db.execute(select(User.username, User.full_name))).all()}

    rows, counts = [], {"open": 0, "won": 0, "lost": 0}
    for lead, dealer in pairs:
        qs = sorted(by_lead.get(lead.id, []), key=lambda x: x.created_at or app_now(), reverse=True)
        state = lead_state(qs)
        counts[state] += 1
        if status and state != status:
            continue
        for i, qt in enumerate(qs or [None]):
            pd = None
            if qt is not None and qt.payment_status:
                pd = qt.payment_date if (qt.payment_status == "done" and qt.payment_date) else qt.payment_requested_at
            rows.append({"lead": lead, "dealer": dealer, "state": state, "q": qt, "pay_date": pd,
                         "first": i == 0, "n": len(qs), "call": last_calls.get(dealer.id),
                         "owner": names.get(dealer.assigned_to, dealer.assigned_to) if dealer.assigned_to else None})
    owners = []
    if all_:
        owners = sorted({d.assigned_to for _, d in pairs if d.assigned_to} | ({owner} if owner else set()))
        owners = [(o, names.get(o, o)) for o in owners]
    return templates.TemplateResponse("telecaller_leads/list.html", {
        "request": request, "current_user": current_user, "rows": rows, "counts": counts,
        "lead_total": sum(counts.values()), "status": status, "owner": owner, "owners": owners, "sees_all": all_,
    })


@router.get("/telecaller-leads/{lead_id}", response_class=HTMLResponse)
async def lead_detail(request: Request, lead_id: str, db: AsyncSession = Depends(get_db),
                      current_user: User = Depends(require_sales)):
    """Lead Detail (2026-12-09, Pankaj): the Dealer Detail page for one lead.
    Opened from Lead ID links (Dealer Detail, Telecaller Lead). Same access as
    the Dealer page; Admin / Manager open any lead, others only leads of
    dealers assigned to them (the Telecaller Lead rule)."""
    import uuid as _uuid
    from routers.dealers import dealer_page_response
    try:
        _uuid.UUID(lead_id)
    except ValueError:
        return RedirectResponse(url="/dealers?error=Lead+not+found", status_code=302)
    lead = await db.get(DealerLead, _uuid.UUID(lead_id))
    dealer = await db.get(Dealer, lead.dealer_id) if lead else None
    if not lead or not dealer:
        return RedirectResponse(url="/dealers?error=Lead+not+found", status_code=302)
    if not sees_all(current_user) and dealer.assigned_to != current_user.username:
        return RedirectResponse(url="/dealers?error=This+lead+belongs+to+another+user", status_code=302)
    return await dealer_page_response(request, db, current_user, dealer, lead=lead)


@router.post("/telecaller-leads/delete", dependencies=[Depends(verify_csrf)])
async def delete_leads(request: Request, lead_ids: str = Form(default=""),
                       db: AsyncSession = Depends(get_db), current_user: User = Depends(delete_perm)):
    """Permanently delete the ticked leads and every quotation (with its lines)
    made under them (2026-12-14, Pankaj). An audit entry per lead is written
    first, with its quotations listed, since the rows are gone after commit.
    Only leads the user can see on the page (sees_all / own dealers)."""
    import uuid as _uuid
    ids = []
    for x in (lead_ids or "").split(","):
        try:
            ids.append(_uuid.UUID(x.strip()))
        except ValueError:
            continue
    if not ids:
        return RedirectResponse(url="/telecaller-leads?error=Tick+the+leads+to+delete", status_code=302)
    q = select(DealerLead, Dealer).join(Dealer, Dealer.id == DealerLead.dealer_id).where(DealerLead.id.in_(ids))
    if not sees_all(current_user):
        q = q.where(Dealer.assigned_to == current_user.username)
    pairs = (await db.execute(q)).all()
    if not pairs:
        return RedirectResponse(url="/telecaller-leads?error=Those+leads+no+longer+exist", status_code=302)
    quotes = (await db.execute(select(DealerQuotation).where(
        DealerQuotation.lead_id.in_([l.id for l, _ in pairs])))).scalars().all()
    by_lead = {}
    for qt in quotes:
        by_lead.setdefault(qt.lead_id, []).append(qt)
    for lead, dealer in pairs:
        qs = by_lead.get(lead.id, [])
        await audit(db, user=current_user, action="TELECALLER_LEAD_DELETED", table_name="dealer_leads",
                    record_id=str(lead.id), request=request,
                    old_value={"lead_number": lead.lead_number, "dealer": dealer.business_name,
                               "dealer_id": str(dealer.id), "created_by": lead.created_by,
                               "quotations": [{"quote_number": qt.quote_number, "status": qt.status,
                                               "total_price": str(qt.total_price or 0),
                                               "payment_status": qt.payment_status} for qt in qs]})
        for qt in qs:
            await db.delete(qt)            # its lines go with it (cascade)
        await db.flush()
        await db.delete(lead)
    await db.commit()
    n = len(pairs)
    return RedirectResponse(url=f"/telecaller-leads?success={n}+lead{'s' if n != 1 else ''}+deleted+permanently",
                            status_code=302)
