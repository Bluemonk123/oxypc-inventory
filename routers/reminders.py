"""Overdue & Pending reminders (2026-12-11, Pankaj).

The alarm-clock icon after the bell in the top bar pulses while anything is
overdue or waiting on someone; clicking it opens a panel with one line per
kind (Overdue Rentals, Overdue Returnables, Rental Payments Due, Dealer
Payments Overdue, Follow-ups Due, telecaller quotations Pending at Manager,
KYC / PO / SO / payment verifications, late deliveries...), each with its
count and a link to the page that lists them.

Each line is only worked out for a user whose role can open that page, and
lines with nothing in them are left out. Whose items (2026-12-11, Pankaj):
admin sees everyone's; anyone else sees only their own items plus those of
the people below them in Report To (a manager sees the team's). So the icon
shows only for people with something of their own / their team's pending. Counts are kept for 60 seconds per
user so page loads don't repeat the queries.
"""
import logging
import time

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import and_, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_current_user
from database import get_db
from models.user import User, UserRole
from utils.timezone import app_now, app_today

router = APIRouter()

_CACHE: dict = {}          # username -> (expires_at, payload)
_TTL = 60


def _role(user) -> str:
    return getattr(user.role, "value", None) or str(user.role)


def _can(user, module, action="enable") -> bool:
    from models.role_permissions import has_perm
    r = _role(user)
    return r == "admin" or has_perm(r, module, action)


async def _count(db, stmt) -> int:
    try:
        return int((await db.execute(stmt)).scalar() or 0)
    except Exception:          # one bad line must not break the panel
        logging.getLogger(__name__).exception("reminders count failed")
        await db.rollback()
        return 0


ROWS_LIMIT = 15      # records shown when a card is opened; the card's page lists all


def _d(v) -> str:
    """'10 Dec' for a date / datetime, '' for none."""
    try:
        return v.strftime("%d %b") if v else ""
    except Exception:
        return ""


def _amt(v) -> str:
    """Screen amount like the rest of the app: \u20b930,000 / \u20b92.45 Lk."""
    try:
        from utils.amounts import amt_text
        return "\u20b9" + amt_text(v)
    except Exception:
        return ""


async def _specs(db: AsyncSession, user: User) -> list:
    """Every reminder kind this user may see: label, icon, tone, the count
    query and how to list its records. Only kinds whose page the user's role
    can open are built, so the summary and the record list share one gate."""
    today = app_today()
    now = app_now()
    specs = []
    # Whose items: None = everyone's (admin); else me + my Report To team.
    if _role(user) == "admin":
        mine = None
    else:
        from services.report_chain import subordinates
        mine = {user.username} | await subordinates(db, user.username)

    def own(*cols):
        if mine is None:
            return true()
        return or_(*[c.in_(mine) for c in cols])

    def add(key, label, count_stmt, url, icon, tone, hint="", rows=None):
        """rows = (select of model rows, ordered; fn(row) -> (title, sub, url))"""
        specs.append({"key": key, "label": label, "count_stmt": count_stmt, "url": url,
                      "icon": icon, "tone": tone, "hint": hint, "rows": rows})

    # ── Rentals / Returnables ────────────────────────────────────────────
    if _can(user, "rentals"):
        from models.rental import RentalRecord as R
        rent = or_(R.rental_type.is_(None), R.rental_type != "returnable")
        retn = R.rental_type == "returnable"
        late = and_(R.status == "active", R.end_date < today)
        rent = and_(rent, own(R.created_by))
        retn = and_(retn, own(R.created_by))

        def rental_row(r, what="Due back"):
            who = r.customer_company or r.person_name or ""
            days = (today - r.end_date).days if r.end_date else 0
            sub = f"{what} {_d(r.end_date)}" + (f" \u00b7 {days} day{'s' if days != 1 else ''} late" if days > 0 else "")
            return (f"{r.rental_number or '#' + str(r.id)}" + (f" \u00b7 {who}" if who else ""), sub, f"/rentals/{r.id}")
        add("rental_overdue", "Overdue Rentals", select(func.count()).where(rent, late),
            "/rentals?od=rental", "bi-calendar-x", "danger", "Return date passed, still out",
            (select(R).where(rent, late).order_by(R.end_date), rental_row))
        add("returnable_overdue", "Overdue Returnables", select(func.count()).where(retn, late),
            "/rentals?od=returnable", "bi-arrow-left-right", "danger", "Return date passed, still out",
            (select(R).where(retn, late).order_by(R.end_date), rental_row))
        pay_due = and_(rent, R.status == "payment_due")
        add("rental_payment_due", "Rental Payments Due", select(func.count()).where(pay_due),
            "/rentals?tab=payment_due", "bi-currency-rupee", "warning", "Returned, money still owed",
            (select(R).where(pay_due).order_by(R.closed_at),
             lambda r: (f"{r.rental_number or '#' + str(r.id)} \u00b7 {r.customer_company or r.person_name or ''}".rstrip(" \u00b7"),
                        f"Returned {_d(r.closed_at)} \u00b7 {_amt(r.total_price)}", f"/rentals/{r.id}")))

    # ── Dealers / Telecalling ───────────────────────────────────────────
    if user.role in (UserRole.admin, UserRole.sales, UserRole.sales_manager, UserRole.telecaller) or _can(user, "dealers"):
        from models.dealers import Dealer, DealerOrder
        from routers.dealers import _ranked_calls_subq
        ids = select(Dealer.id).where(own(Dealer.assigned_to))
        rk = _ranked_calls_subq(ids)
        fu = and_(rk.c.rn == 1, rk.c.call_outcome == "followup", func.date(rk.c.next_followup_date) <= today)

        def dealer_name(d):
            return d.business_name or " ".join(x for x in (d.first_name, d.last_name) if x) or d.dealer_code or f"#{d.id}"
        add("followups_due", "Follow-ups Due", select(func.count()).select_from(rk).where(fu),
            "/dealers?fu_due=1", "bi-telephone-forward", "warning", "Follow-up date today or earlier",
            (select(Dealer, rk.c.next_followup_date).join(rk, rk.c.dealer_id == Dealer.id).where(fu)
             .order_by(rk.c.next_followup_date),
             lambda r: (dealer_name(r[0]), f"Follow up {_d(r[1])}" + (f" \u00b7 {r[0].city}" if r[0].city else ""),
                        f"/dealers/{r[0].id}")))
        from utils.price_export import price_view_block
        if price_view_block(user, "dealers", "/dealers") is None:
            od = and_(DealerOrder.due_amount > 0, DealerOrder.payment_due_date.isnot(None),
                      DealerOrder.payment_due_date < now)
            if mine is not None:
                od = and_(od, DealerOrder.dealer_id.in_(ids))
            add("dealer_payment_overdue", "Dealer Payments Overdue",
                select(func.count()).select_from(DealerOrder).where(od),
                "/dealers/overdue", "bi-cash-coin", "danger", "Payment due date passed",
                (select(DealerOrder, Dealer).join(Dealer, Dealer.id == DealerOrder.dealer_id).where(od)
                 .order_by(DealerOrder.payment_due_date),
                 lambda r: (f"{dealer_name(r[1])} \u00b7 {_amt(r[0].due_amount)}",
                            f"Order {r[0].order_number or '#' + str(r[0].id)} \u00b7 due {_d(r[0].payment_due_date)}",
                            f"/dealers/{r[1].id}")))

    if _can(user, "telesales_dashboard"):
        from models.dealer_quotation import DealerQuotation as Q
        pm = and_(Q.payment_status == "done", Q.status.in_(("added", "negotiation")), own(Q.created_by))
        add("tele_pending_mgr", "Quotations Pending at Manager", select(func.count()).where(pm),
            "/telesales-dashboard", "bi-hourglass-split", "warning", "Paid, waiting for approval",
            (select(Q).where(pm).order_by(Q.created_at),
             lambda q: (f"{q.quote_number or '#' + str(q.id)} \u00b7 {q.customer_name or ''}".rstrip(" \u00b7"),
                        f"{_amt(q.total_price)} \u00b7 by {q.created_by or '-'}", "/telesales-dashboard")))

    # ── Accounts (finance roles) ────────────────────────────────────────
    from routers.accounts import FINANCE_ROLES
    if user.role in FINANCE_ROLES:
        from models.crm import CRMContact as C, CRMPurchaseOrder as PO, CRMSalesOrder as SO, SupplierPayment as SP, CustomerReceipt as CR
        kyc = and_(C.kyc_verified.isnot(True), C.is_trashed.isnot(True),
                   func.coalesce(C.status, "") != "blacklisted", own(C.created_by, C.assigned_to))
        add("kyc_pending", "KYC Pending", select(func.count()).where(kyc),
            "/accounts", "bi-person-vcard", "info", "Accounts waiting for KYC check",
            (select(C).where(kyc).order_by(C.created_at.desc()),
             lambda c: (c.company_name or c.contact_person or c.contact_code or f"#{c.id}",
                        " \u00b7 ".join(x for x in (c.contact_type, c.city, f"added {_d(c.created_at)}") if x),
                        f"/crm/contacts/{c.id}")))
        pov = and_(PO.verified.isnot(True), func.coalesce(PO.status, "") != "cancelled", own(PO.created_by))
        add("po_verify", "Purchase Order Verification Pending", select(func.count()).where(pov),
            "/accounts", "bi-clipboard-check", "info", "",
            (select(PO).where(pov).order_by(PO.created_at.desc()),
             lambda o: (o.po_number or f"PO #{o.id}", f"{_amt(o.total_amount)} \u00b7 {_d(o.po_date or o.created_at)}",
                        f"/crm/purchase-orders/{o.id}")))
        sov = and_(SO.verified.isnot(True), SO.status != "cancelled", own(SO.created_by))
        add("so_verify", "Sales Order Verification Pending", select(func.count()).where(sov),
            "/accounts", "bi-clipboard-check", "info", "",
            (select(SO).where(sov).order_by(SO.created_at.desc()),
             lambda o: (o.so_number or f"SO #{o.id}", f"{_amt(o.total_amount)} \u00b7 {_d(o.so_date or o.created_at)}",
                        f"/crm/sales-orders/{o.id}")))
        spv = and_(SP.verified.isnot(True), own(SP.created_by))
        add("sp_verify", "Supplier Payment Verification Pending", select(func.count()).where(spv),
            "/accounts", "bi-wallet2", "info", "",
            (select(SP).where(spv).order_by(SP.created_at.desc()),
             lambda p_: (f"{_amt(p_.amount)} \u00b7 {p_.payment_mode or ''}".rstrip(" \u00b7"),
                         f"{_d(p_.payment_date)}" + (f" \u00b7 Ref {p_.reference_no}" if p_.reference_no else ""), "/accounts")))
        crv = and_(CR.verified.isnot(True), own(CR.created_by))
        add("cr_verify", "Customer Payment Verification Pending", select(func.count()).where(crv),
            "/accounts", "bi-wallet2", "info", "",
            (select(CR).where(crv).order_by(CR.created_at.desc()),
             lambda p_: (f"{_amt(p_.amount)} \u00b7 {p_.payment_mode or ''}".rstrip(" \u00b7"),
                         f"{_d(p_.receipt_date)}" + (f" \u00b7 Ref {p_.reference_no}" if p_.reference_no else ""), "/accounts")))

    # ── Procurement deliveries ──────────────────────────────────────────
    if _can(user, "crm_purchase_orders"):
        from models.crm import CRMPurchaseOrder as PO
        pl = and_(PO.expected_delivery_date < today,
                  func.coalesce(PO.status, "").notin_(("received", "cancelled")), own(PO.created_by))
        add("po_late", "Purchase Orders Past Delivery Date", select(func.count()).where(pl),
            "/crm/purchase-orders", "bi-truck", "warning", "Not received yet",
            (select(PO).where(pl).order_by(PO.expected_delivery_date),
             lambda o: (o.po_number or f"PO #{o.id}", f"Expected {_d(o.expected_delivery_date)} \u00b7 {_amt(o.total_amount)}",
                        f"/crm/purchase-orders/{o.id}")))
        pp = and_(PO.payment_status == "pending",
                  func.coalesce(PO.status, "").in_(("issued", "acknowledged", "received")), own(PO.created_by))
        add("po_payment", "Purchase Order Payments Pending", select(func.count()).where(pp),
            "/crm/purchase-orders", "bi-currency-rupee", "warning", "Issued, not paid",
            (select(PO).where(pp).order_by(PO.created_at),
             lambda o: (o.po_number or f"PO #{o.id}", f"{_amt(o.total_amount)} \u00b7 {o.status or ''}".rstrip(" \u00b7"),
                        f"/crm/purchase-orders/{o.id}")))
    if _can(user, "crm_sales_opp"):
        from models.crm import CRMSalesOrder as SO
        sl = and_(SO.expected_delivery_date < today, SO.status == "open", own(SO.created_by))
        add("so_late", "Sales Orders Past Delivery Date", select(func.count()).where(sl),
            "/crm/sales-orders", "bi-truck", "warning", "Still open",
            (select(SO).where(sl).order_by(SO.expected_delivery_date),
             lambda o: (o.so_number or f"SO #{o.id}", f"Expected {_d(o.expected_delivery_date)} \u00b7 {_amt(o.total_amount)}",
                        f"/crm/sales-orders/{o.id}")))
    return specs


async def _summary(db: AsyncSession, user: User) -> list:
    out = []
    for sp in await _specs(db, user):
        n = await _count(db, sp["count_stmt"])
        if n:
            out.append({"key": sp["key"], "label": sp["label"], "count": n, "url": sp["url"],
                        "icon": sp["icon"], "tone": sp["tone"], "hint": sp["hint"]})
    order = {"danger": 0, "warning": 1, "info": 2}
    out.sort(key=lambda e: order.get(e["tone"], 3))
    return out


@router.get("/reminders/items")
async def reminders_items(key: str, db: AsyncSession = Depends(get_db),
                          current_user: User = Depends(get_current_user)):
    """The records behind one card (opened from the stack): up to ROWS_LIMIT,
    oldest / most urgent first, each with a link. Same gate and same 'whose
    items' rule as the counts."""
    sp = next((s for s in await _specs(db, current_user) if s["key"] == key), None)
    if not sp or not sp["rows"]:
        return JSONResponse({"rows": [], "more": 0})
    stmt, fmt = sp["rows"]
    try:
        res = (await db.execute(stmt.limit(ROWS_LIMIT))).all()
    except Exception:
        logging.getLogger(__name__).exception("reminders items failed: %s", key)
        await db.rollback()
        return JSONResponse({"rows": [], "more": 0, "error": True})
    rows = []
    for r in res:
        obj = r[0] if len(r) == 1 else r
        try:
            title, sub, url = fmt(obj)
        except Exception:
            continue
        rows.append({"title": title, "sub": sub, "url": url})
    total = await _count(db, sp["count_stmt"])
    return JSONResponse({"rows": rows, "more": max(0, total - len(rows)), "url": sp["url"]})


@router.get("/reminders/summary")
async def reminders_summary(fresh: int = 0, db: AsyncSession = Depends(get_db),
                            current_user: User = Depends(get_current_user)):
    key = current_user.username
    hit = _CACHE.get(key)
    if hit and hit[0] > time.time() and not fresh:
        return JSONResponse(hit[1])
    items = await _summary(db, current_user)
    payload = {"items": items, "total": sum(i["count"] for i in items)}
    _CACHE[key] = (time.time() + _TTL, payload)
    return JSONResponse(payload)
