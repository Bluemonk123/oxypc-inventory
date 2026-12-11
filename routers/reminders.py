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


async def _summary(db: AsyncSession, user: User) -> list:
    today = app_today()
    now = app_now()
    out = []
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

    def add(key, label, n, url, icon, tone, hint=""):
        if n:
            out.append({"key": key, "label": label, "count": n, "url": url,
                        "icon": icon, "tone": tone, "hint": hint})

    # ── Rentals / Returnables ────────────────────────────────────────────
    if _can(user, "rentals"):
        from models.rental import RentalRecord
        rent = or_(RentalRecord.rental_type.is_(None), RentalRecord.rental_type != "returnable")
        retn = RentalRecord.rental_type == "returnable"
        late = and_(RentalRecord.status == "active", RentalRecord.end_date < today)
        rent = and_(rent, own(RentalRecord.created_by))
        retn = and_(retn, own(RentalRecord.created_by))
        add("rental_overdue", "Overdue Rentals",
            await _count(db, select(func.count()).where(rent, late)),
            "/rentals?od=rental", "bi-calendar-x", "danger", "Return date passed, still out")
        add("returnable_overdue", "Overdue Returnables",
            await _count(db, select(func.count()).where(retn, late)),
            "/rentals?od=returnable", "bi-arrow-left-right", "danger", "Return date passed, still out")
        add("rental_payment_due", "Rental Payments Due",
            await _count(db, select(func.count()).where(rent, RentalRecord.status == "payment_due")),
            "/rentals?tab=payment_due", "bi-currency-rupee", "warning", "Returned, money still owed")

    # ── Dealers / Telecalling ───────────────────────────────────────────
    if user.role in (UserRole.admin, UserRole.sales, UserRole.sales_manager, UserRole.telecaller) or _can(user, "dealers"):
        from models.dealers import Dealer, DealerOrder
        from routers.dealers import _ranked_calls_subq
        ids = select(Dealer.id).where(own(Dealer.assigned_to))
        rk = _ranked_calls_subq(ids)
        add("followups_due", "Follow-ups Due",
            await _count(db, select(func.count()).select_from(rk).where(
                rk.c.rn == 1, rk.c.call_outcome == "followup",
                func.date(rk.c.next_followup_date) <= today)),
            "/dealers?fu_due=1", "bi-telephone-forward", "warning", "Follow-up date today or earlier")
        from utils.price_export import price_view_block
        if price_view_block(user, "dealers", "/dealers") is None:
            dq = select(func.count()).select_from(DealerOrder).where(
                DealerOrder.due_amount > 0, DealerOrder.payment_due_date.isnot(None),
                DealerOrder.payment_due_date < now)
            if mine is not None:
                dq = dq.where(DealerOrder.dealer_id.in_(ids))
            add("dealer_payment_overdue", "Dealer Payments Overdue", await _count(db, dq),
                "/dealers/overdue", "bi-cash-coin", "danger", "Payment due date passed")

    if _can(user, "telesales_dashboard"):
        from models.dealer_quotation import DealerQuotation
        add("tele_pending_mgr", "Quotations Pending at Manager",
            await _count(db, select(func.count()).where(
                DealerQuotation.payment_status == "done",
                DealerQuotation.status.in_(("added", "negotiation")), own(DealerQuotation.created_by))),
            "/telesales-dashboard", "bi-hourglass-split", "warning", "Paid, waiting for approval")

    # ── Accounts (finance roles) ────────────────────────────────────────
    from routers.accounts import FINANCE_ROLES
    if user.role in FINANCE_ROLES:
        from models.crm import CRMContact, CRMPurchaseOrder, CRMSalesOrder, SupplierPayment, CustomerReceipt
        add("kyc_pending", "KYC Pending",
            await _count(db, select(func.count()).where(
                CRMContact.kyc_verified.isnot(True), CRMContact.is_trashed.isnot(True),
                func.coalesce(CRMContact.status, "") != "blacklisted",
                own(CRMContact.created_by, CRMContact.assigned_to))),
            "/accounts", "bi-person-vcard", "info", "Accounts waiting for KYC check")
        add("po_verify", "Purchase Order Verification Pending",
            await _count(db, select(func.count()).where(
                CRMPurchaseOrder.verified.isnot(True),
                func.coalesce(CRMPurchaseOrder.status, "") != "cancelled", own(CRMPurchaseOrder.created_by))),
            "/accounts", "bi-clipboard-check", "info")
        add("so_verify", "Sales Order Verification Pending",
            await _count(db, select(func.count()).where(
                CRMSalesOrder.verified.isnot(True), CRMSalesOrder.status != "cancelled",
                own(CRMSalesOrder.created_by))),
            "/accounts", "bi-clipboard-check", "info")
        add("sp_verify", "Supplier Payment Verification Pending",
            await _count(db, select(func.count()).where(SupplierPayment.verified.isnot(True), own(SupplierPayment.created_by))),
            "/accounts", "bi-wallet2", "info")
        add("cr_verify", "Customer Payment Verification Pending",
            await _count(db, select(func.count()).where(CustomerReceipt.verified.isnot(True), own(CustomerReceipt.created_by))),
            "/accounts", "bi-wallet2", "info")

    # ── Procurement deliveries ──────────────────────────────────────────
    if _can(user, "crm_purchase_orders"):
        from models.crm import CRMPurchaseOrder
        add("po_late", "Purchase Orders Past Delivery Date",
            await _count(db, select(func.count()).where(
                CRMPurchaseOrder.expected_delivery_date < today,
                func.coalesce(CRMPurchaseOrder.status, "").notin_(("received", "cancelled")),
                own(CRMPurchaseOrder.created_by))),
            "/crm/purchase-orders", "bi-truck", "warning", "Not received yet")
        add("po_payment", "Purchase Order Payments Pending",
            await _count(db, select(func.count()).where(
                CRMPurchaseOrder.payment_status == "pending",
                func.coalesce(CRMPurchaseOrder.status, "").in_(("issued", "acknowledged", "received")),
                own(CRMPurchaseOrder.created_by))),
            "/crm/purchase-orders", "bi-currency-rupee", "warning", "Issued, not paid")
    if _can(user, "crm_sales_opp"):
        from models.crm import CRMSalesOrder
        add("so_late", "Sales Orders Past Delivery Date",
            await _count(db, select(func.count()).where(
                CRMSalesOrder.expected_delivery_date < today, CRMSalesOrder.status == "open",
                own(CRMSalesOrder.created_by))),
            "/crm/sales-orders", "bi-truck", "warning", "Still open")

    order = {"danger": 0, "warning": 1, "info": 2}
    out.sort(key=lambda e: order.get(e["tone"], 3))
    return out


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
