"""Checks between deal stages (2026-12-25, Pankaj — TagBlu process review).
Shared by Supplier Deals and Customer Deals; the stages themselves do not change.

  1. Next Stage stops while an approval of the current stage is pending.
  2. Mark WON needs an approved quote and a Purchase Order / Sales Order.
  3. A supplier quote is approved only once the supplier's KYC is verified.
  4. Whoever created the deal, its quote or its PO cannot approve it.
  5. Payment is Done only when the order is fully paid (services/deal_payments.py).
  6. An approved quote is locked; only an admin reopens it, with a reason.
  7. Margin MIN_MARGIN % or more: Quote Level 1 is mandatory, Level 2 is Not Required.
     Under MIN_MARGIN % (or not known): Level 1 and Level 2 are both mandatory (2026-12-26).
  8. A quantity difference between GRN and PO needs a reason to close the deal.

For 1-3 an admin may go ahead with a reason, kept in the Activity Log and audit.
"""
from decimal import Decimal
from sqlalchemy import select

MIN_MARGIN = 5
QUOTE_KEYS = ("quote_l1", "quote_l2")
FULLY_PAID_TOLERANCE = Decimal("1")      # rounding


def role_of(user) -> str:
    return str(getattr(getattr(user, "role", None), "value", getattr(user, "role", "")) or "").lower()


def is_admin(user) -> bool:
    return role_of(user) == "admin"


def _dec(v) -> Decimal:
    return Decimal(str(v or 0))


def _m(kind):
    from models.crm import (CRMQuote, CRMSourcingStep, CRMSalesStep, SOURCING_STAGES, SALES_STAGES,
                            SOURCING_STAGE_STEPS, SALES_STAGE_STEPS)
    if kind == "supplier":
        return CRMSourcingStep, SOURCING_STAGES, SOURCING_STAGE_STEPS, CRMQuote.sourcing_deal_id
    return CRMSalesStep, SALES_STAGES, SALES_STAGE_STEPS, CRMQuote.opportunity_id


async def steps_of(db, kind, deal_id) -> dict:
    Step = _m(kind)[0]
    return {s.step_key: s for s in (await db.execute(select(Step).where(Step.deal_id == deal_id))).scalars().all()}


async def current_quote(db, kind, deal):
    """The deal's latest quote (a Customer Deal's own quote_id wins)."""
    from models.crm import CRMQuote
    if kind == "customer" and getattr(deal, "quote_id", None):
        q = (await db.execute(select(CRMQuote).where(CRMQuote.id == deal.quote_id))).scalar_one_or_none()
        if q:
            return q
    return (await db.execute(select(CRMQuote).where(_m(kind)[3] == deal.id)
                             .order_by(CRMQuote.created_at.desc()).limit(1))).scalars().first()


async def latest_po(db, deal):
    from models.crm import CRMPurchaseOrder
    return (await db.execute(select(CRMPurchaseOrder).where(
        CRMPurchaseOrder.deal_id == deal.id, CRMPurchaseOrder.status.is_distinct_from("cancelled"))
        .order_by(CRMPurchaseOrder.created_at.desc()).limit(1))).scalars().first()


async def latest_so(db, deal):
    from models.crm import CRMSalesOrder
    return (await db.execute(select(CRMSalesOrder).where(
        CRMSalesOrder.deal_id == deal.id, CRMSalesOrder.status.is_distinct_from("cancelled"))
        .order_by(CRMSalesOrder.created_at.desc()).limit(1))).scalars().first()


# ── 7. Margin ────────────────────────────────────────────────────────────────
async def margin_pct(db, kind, deal):
    """Margin %, or None when it cannot be worked out.
    Supplier Deal: (Total Asking - Total Offer) / Total Asking, as on the Pricing card.
    Customer Deal: (quote total - cost) / quote total; cost = Our Cost on the Pricing
    card, else the cost of its linked Lot for that quantity."""
    if kind == "supplier":
        ask, offer = _dec(deal.asking_price_total), _dec(deal.our_offer_total)
        return float((ask - offer) / ask * 100) if ask > 0 and offer > 0 else None
    from models.crm import CRMQuoteItem
    from services.opportunity_lot import lot_for_opportunity
    lot, quote = await lot_for_opportunity(db, deal.id), await current_quote(db, kind, deal)
    total = _dec(quote.total_amount) if quote else Decimal(0)
    if deal.cost_total is not None and total > 0:      # 0 = no cost, entered on purpose
        return float((total - _dec(deal.cost_total)) / total * 100)
    if not lot or total <= 0 or _dec(lot.buying_price) <= 0 or not lot.qty:
        return None
    qty = sum(int(n or 0) for n in (await db.execute(
        select(CRMQuoteItem.quantity).where(CRMQuoteItem.quote_id == quote.id))).scalars().all())
    # a quote for the whole lot may be a single line: never count more than the lot
    cost = _dec(lot.buying_price) if qty <= 1 else _dec(lot.buying_price) * min(qty, lot.qty) / lot.qty
    return float((total - cost) / total * 100)


async def level2_needed(db, kind, deal) -> bool:
    m = await margin_pct(db, kind, deal)
    return m is None or m < MIN_MARGIN


def level2_reason(margin) -> str:
    return "margin is not known" if margin is None else f"margin is below {MIN_MARGIN}%"


# ── 1 / 2. Approvals ─────────────────────────────────────────────────────────
async def approval_problems(db, kind, deal, stage) -> list:
    """What is still open among the approvals of `stage`."""
    _Step, stages, stage_steps, _fk = _m(kind)
    steps, label, out = await steps_of(db, kind, deal.id), dict(stages).get(stage, stage), []
    for key, lvl, t in stage_steps.get(stage, []):
        if t != "approval":
            continue
        st = steps.get(key)
        status = st.status if st else "pending"
        if status == "approved":
            continue
        why = ""
        if key == "quote_l2":
            if not await level2_needed(db, kind, deal):
                continue                          # Not Required
            why = f" ({level2_reason(await margin_pct(db, kind, deal))})"
        if status == "rejected":
            out.append(f"{label} {lvl} approval was rejected")
        elif not st or not st.assigned_to:
            out.append(f"{label} {lvl} approver is not assigned{why}")
        else:
            out.append(f"{label} {lvl} approval is pending{why}")
    return out


async def quote_approved(db, kind, deal) -> bool:
    return not await approval_problems(db, kind, deal, "quote")


async def quote_approved_ids(db, kind, deals) -> set:
    """Ids (str) of the deals whose quote approvals are complete."""
    return {str(d.id) for d in deals if await quote_approved(db, kind, d)}


async def next_problems(db, kind, deal) -> list:
    """Why Next Stage has to wait."""
    out = await approval_problems(db, kind, deal, deal.stage)
    if deal.stage == "payment":
        due, paid, balance = await balance_of(db, kind, deal)
        out = [p for p in out if "rejected" in p] or (["Payment is not verified by Accounts yet"] if out else [])
        if due > 0 and balance > 0:
            out.append("Payment is not complete")      # the amount shows only with Pricing permission
    return out


async def won_problems(db, kind, deal) -> list:
    """Why the deal cannot be marked WON yet."""
    out = await approval_problems(db, kind, deal, "quote")
    if deal.stage not in ("quote", "lead"):
        out += [p for p in await approval_problems(db, kind, deal, deal.stage) if p not in out]
    if kind == "supplier" and not await latest_po(db, deal):
        out.append("No Purchase Order is made yet")
    if kind == "customer" and not await latest_so(db, deal):
        out.append("No Sales Order is made yet")
    return out


def stop_message(problems, user) -> str:
    msg = "Not yet: " + "; ".join(problems)
    return msg + (". As admin, enter a reason to go ahead" if is_admin(user) else "")


def may_override(user, reason) -> bool:
    return is_admin(user) and bool((reason or "").strip())


# ── 3 / 4. Who may approve, and when ─────────────────────────────────────────
async def own_work(db, kind, deal, step_key, username) -> str | None:
    """Text when `username` created what this approval is about, else None."""
    if not username or step_key == "payment_l1":
        return None                               # payments are verified by Accounts
    if deal.created_by == username:
        return "created this deal"
    if step_key in QUOTE_KEYS or step_key.startswith("negotiation"):
        q = await current_quote(db, kind, deal)
        if q and q.created_by == username:
            return "created this quote"
    if step_key == "po_l1":
        po = await latest_po(db, deal)
        if po and po.created_by == username:
            return "created this Purchase Order"
    return None


async def kyc_problem(db, kind, deal) -> str | None:
    if kind != "supplier":
        return None
    from models.crm import CRMContact
    c = (await db.execute(select(CRMContact).where(CRMContact.id == deal.contact_id))).scalar_one_or_none() if deal.contact_id else None
    if c is None:
        return "No supplier is selected on this deal, so KYC cannot be checked"
    return None if c.kyc_verified else f"KYC of {c.company_name} is not verified"


NOT_REQUIRED = f"Quote Level 2 is Not Required: margin is {MIN_MARGIN}% or more"


async def not_required(db, kind, deal, step_key) -> bool:
    return step_key == "quote_l2" and not await level2_needed(db, kind, deal)


async def approve_stop(db, kind, deal, step_key, user, note) -> tuple:
    """Before an Approve. Returns (message to stop with | None, override text | None)."""
    if step_key == "payment_l1":
        return "Payments are verified on the Accounts page", None
    own = await own_work(db, kind, deal, step_key, user.username)
    if own:
        return f"You {own}, so someone else has to approve it", None
    if step_key in QUOTE_KEYS:
        kyc = await kyc_problem(db, kind, deal)
        if kyc:
            if may_override(user, note):
                return None, f"Approved without KYC by admin: {kyc}"
            return kyc + (". As admin, enter the reason in Remark to approve anyway" if is_admin(user) else ""), None
    return None, None


# ── 6. Quote lock ────────────────────────────────────────────────────────────
async def lock_quote(db, kind, deal, user, request=None):
    """All needed levels approved: the quote is Approved, so it can no longer be edited."""
    q = await current_quote(db, kind, deal)
    if q and q.status not in ("approved", "rejected"):
        from services.audit_engine import audit
        await audit(db, action="CRM_QUOTE_STATUS_CHANGED", user=user, table_name="crm_quotes", record_id=str(q.id),
                    old_value={"status": q.status}, new_value={"status": "approved", "via": "quote approvals"}, request=request)
        q.status = "approved"
    return q


async def unlock_quote(db, kind, deal_id):
    """The quote approvals are asked again: its quote can be edited again."""
    from models.crm import CRMQuote
    q = (await db.execute(select(CRMQuote).where(_m(kind)[3] == deal_id)
                          .order_by(CRMQuote.created_at.desc()).limit(1))).scalars().first()
    if q and q.status == "approved":
        q.status = "negotiation"


async def reset_quote_approvals(db, kind, deal) -> bool:
    """Quote changed after approval (new quote, or reopened by an admin): approve again."""
    from services.stage_advance import reopen_approvals
    Step, _s, stage_steps, _fk = _m(kind)
    return bool(await reopen_approvals(db, Step, deal.id, "quote", stage_steps))


async def deal_of_quote(db, quote):
    """(kind, deal) of a quote, or (None, None)."""
    from models.crm import CRMSourcingDeal, CRMSalesOpportunity
    if quote.sourcing_deal_id:
        d = (await db.execute(select(CRMSourcingDeal).where(CRMSourcingDeal.id == quote.sourcing_deal_id))).scalar_one_or_none()
        return ("supplier", d) if d else (None, None)
    if quote.opportunity_id:
        d = (await db.execute(select(CRMSalesOpportunity).where(CRMSalesOpportunity.id == quote.opportunity_id))).scalar_one_or_none()
        return ("customer", d) if d else (None, None)
    return None, None


# ── 5. Payment ───────────────────────────────────────────────────────────────
async def balance_of(db, kind, deal) -> tuple:
    """(order total, verified payments, balance) of the deal's latest PO / Sales Order."""
    from sqlalchemy import or_
    from models.crm import SupplierPayment, CustomerReceipt
    if kind == "supplier":
        order, Pay = await latest_po(db, deal), SupplierPayment
        cond = [Pay.sourcing_deal_id == deal.id] + ([Pay.po_id == order.id] if order else [])
    else:
        order, Pay = await latest_so(db, deal), CustomerReceipt
        cond = [Pay.opportunity_id == deal.id] + ([Pay.so_id == order.id] if order else [])
    due = _dec(order.total_amount) if order else Decimal(0)
    paid = sum((_dec(a) for a in (await db.execute(
        select(Pay.amount).where(or_(*cond), Pay.verified.is_(True)))).scalars().all()), Decimal(0))
    balance = due - paid
    return due, paid, (balance if balance >= FULLY_PAID_TOLERANCE else Decimal(0))


# ── 8. Received quantity against the PO ──────────────────────────────────────
async def po_by_number(db, number):
    """The CRM Purchase Order with this number, or None."""
    from sqlalchemy import func
    from models.crm import CRMPurchaseOrder
    n = (number or "").strip().lower()
    if not n:
        return None
    return (await db.execute(select(CRMPurchaseOrder).where(
        func.lower(CRMPurchaseOrder.po_number) == n, CRMPurchaseOrder.status.is_distinct_from("cancelled")))).scalars().first()


async def po_quantity(db, po_id) -> int:
    from models.crm import CRMPOLineItem
    return sum(int(q or 0) for q in (await db.execute(
        select(CRMPOLineItem.quantity).where(CRMPOLineItem.po_id == po_id))).scalars().all())


async def receipt_of_po(db, po) -> dict:
    """Ordered / received on one PO. A GRN counts its validated quantity, else the
    physical, else the invoice quantity. GRNs typed before the link existed are
    found by their PO Number."""
    from sqlalchemy import func, or_
    from models.grn_import import GRNImport
    grns = (await db.execute(select(GRNImport).where(
        GRNImport.is_deleted.isnot(True),
        or_(GRNImport.crm_po_id == po.id, func.lower(func.trim(GRNImport.po_number)) == po.po_number.lower()))
        .order_by(GRNImport.created_at))).scalars().all()
    got = 0
    for g in grns:
        got += int(next((q for q in (g.received_qty, g.physical_quantity, g.quantity) if q is not None), 0))
    return {"po": po.po_number, "ordered": await po_quantity(db, po.id), "received": got,
            "grns": [g.grn_number for g in grns]}


async def receipt_of(db, deal):
    po = await latest_po(db, deal)
    return await receipt_of_po(db, po) if po else None


def receipt_problem(r) -> str | None:
    if not r or not r["ordered"]:
        return None
    if not r["grns"]:
        return f"No GRN is made for {r['po']} yet"
    diff = r["received"] - r["ordered"]
    if not diff:
        return None
    return f"{r['po']}: received {r['received']} of {r['ordered']}, {abs(diff)} {'extra' if diff > 0 else 'short'}"


# ── For the deal pages ───────────────────────────────────────────────────────
async def page_checks(db, kind, deal, next_stage, can_mark) -> dict:
    margin = await margin_pct(db, kind, deal)
    due, paid, balance = await balance_of(db, kind, deal)
    received = await receipt_of(db, deal) if kind == "supplier" else None
    return {"receipt": received, "receipt_problem": receipt_problem(received),
            "next": await next_problems(db, kind, deal) if next_stage else [],
            "won": await won_problems(db, kind, deal) if can_mark else [],
            "l2_needed": margin is None or margin < MIN_MARGIN, "l2_reason": level2_reason(margin),
            "min_margin": MIN_MARGIN, "quote_ok": await quote_approved(db, kind, deal),
            "due": due, "paid": paid, "balance": balance}


# ── 9. Closing date + OEM on a new deal ──────────────────────────────────────
def missing_fields(close_date, oem) -> str | None:
    miss = ([] if close_date else ["Expected Close Date"]) + ([] if (oem or "").strip() else ["OEM"])
    return f"Fill in {' and '.join(miss)}" if miss else None


async def oem_of_quote(db, quote) -> str:
    """OEM of a deal made from a quote: the one brand on its lines, else Mixed."""
    from models.crm import CRMQuoteItem
    from utils.master_data import master_options
    try:
        brands = {str(b).strip().lower(): str(b).strip() for b in master_options("brand")}
    except Exception:
        brands = {}
    found = set()
    for it in (await db.execute(select(CRMQuoteItem).where(CRMQuoteItem.quote_id == quote.id))).scalars().all():
        text = " ".join(filter(None, [it.make, it.device_type])).lower()
        found |= {name for low, name in brands.items() if low and f" {low} " in f" {text} "}
    return found.pop() if len(found) == 1 else "Mixed"
