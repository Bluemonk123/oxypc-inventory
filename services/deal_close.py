"""Won / Lost before Payment, Close Deal, ReOpen Request (2026-12-08, Pankaj).

Both Supplier Deals (crm_sourcing_deals) and Customer Deals (crm_sales_opportunities):

  … Purchase Order / Sales Order → Won | Lost → Payment → Stock Received / Handover → Closed

* Mark WON  — only before Payment: outcome = won, won_at; the deal moves straight
  on to Payment (its approvals asked again).
* Mark LOST — only before Payment: outcome = lost, lost_at; the deal ends at Lost.
* Close Deal — a Won deal once it reaches Stock Received / Handover, a Lost deal
  right away: stage = closed, closed_at. outcome keeps Won / Lost for reports.
* ReOpen Request — on a Closed deal, with a reason: a crm_deal_reopen_requests row,
  listed on the Activity Board ("Deal ReOpen Request").
"""
from utils.timezone import app_now

KINDS = {
    "supplier": {"label": "Supplier Deal", "number": "deal_number", "url": "/crm/sourcing/",
                 "deal_type": "sourcing", "table": "crm_sourcing_deals"},
    "customer": {"label": "Customer Deal", "number": "opp_number", "url": "/crm/sales/",
                 "deal_type": "sales", "table": "crm_sales_opportunities"},
}


def _stages(kind):
    from models.crm import SOURCING_STAGES, SALES_STAGES, SOURCING_STAGE_STEPS, SALES_STAGE_STEPS, CRMSourcingStep, CRMSalesStep
    return ((SOURCING_STAGES, SOURCING_STAGE_STEPS, CRMSourcingStep) if kind == "supplier"
            else (SALES_STAGES, SALES_STAGE_STEPS, CRMSalesStep))


def flow(kind):
    """Stage keys Next Stage walks through (no won / lost / closed)."""
    stages, _ss, _st = _stages(kind)
    return [k for k, _ in stages if k not in ("won", "lost", "closed")]


def can_decide(kind, deal) -> bool:
    """Mark WON / LOST: an open deal that has not reached Payment yet."""
    order = flow(kind)
    return (deal.stage in order and order.index(deal.stage) < order.index("payment")
            and getattr(deal, "outcome", None) is None)


def can_close(kind, deal) -> bool:
    """Close Deal: a Lost deal any time; a Won deal at Stock Received / Handover."""
    if deal.stage == "lost":
        return True
    # a deal that reached the stock stage before Won / Lost moved before Payment has
    # no outcome yet: it went through Payment, so it counts as Won (2026-12-08)
    return deal.stage == "received" and getattr(deal, "outcome", None) != "lost"


def can_reopen_request(deal) -> bool:
    return deal.stage == "closed"


def _note(kind, deal, user, text):
    from models.crm import CRMActivity
    return CRMActivity(contact_id=deal.contact_id, deal_id=deal.id, deal_type=KINDS[kind]["deal_type"],
                       activity_type="note", summary=text, performed_by=user.username, outcome="done")


async def mark(db, kind, deal, decision, user, reason=None, request=None, override_reason=None):
    """decision 'won' / 'lost'. Returns (ok, message)."""
    from services.audit_engine import audit
    from services.stage_advance import reopen_approvals
    if decision not in ("won", "lost"):
        return False, "Choose Won or Lost"
    if getattr(deal, "outcome", None) or deal.stage in ("won", "lost", "closed"):
        return False, f"Deal is already marked {(deal.outcome or deal.stage).upper()}"
    if not can_decide(kind, deal):
        return False, "Won / Lost is decided before Payment"
    # Quote approved and PO / Sales Order made first (2026-12-25) — an admin may go ahead with a reason
    override = None
    if decision == "won":
        from services.deal_checks import won_problems, stop_message, may_override
        problems = await won_problems(db, kind, deal)
        if problems:
            if not may_override(user, override_reason):
                return False, stop_message(problems, user)
            override = {"reason": override_reason.strip()[:500], "skipped": problems}
    stages, stage_steps, Step = _stages(kind)
    now, old = app_now(), deal.stage
    deal.outcome = decision
    if reason:
        deal.win_loss_reason = reason.strip()[:2000]
    if decision == "won":
        deal.won_at = now
        deal.stage = "payment"
        text = "Deal marked WON — moved to Payment"
        if await reopen_approvals(db, Step, deal.id, "payment", stage_steps):
            text += " — its approvals reset to Pending"
    else:
        deal.lost_at = now
        deal.stage = "lost"
        text = "Deal marked LOST"
    if deal.win_loss_reason and reason:
        text += f" — {deal.win_loss_reason}"
    if override:
        text += f" — by admin without: {'; '.join(override['skipped'])}. Reason: {override['reason']}"
    db.add(_note(kind, deal, user, text))
    await audit(db, action="CRM_DEAL_MARKED_" + decision.upper(), user=user, table_name=KINDS[kind]["table"],
                record_id=str(deal.id), old_value={"stage": old},
                new_value={"stage": deal.stage, "outcome": decision, "win_loss_reason": deal.win_loss_reason,
                           **({"override": override} if override else {})},
                request=request)
    return True, f"{getattr(deal, KINDS[kind]['number'])} marked {decision.upper()}"


async def close(db, kind, deal, user, request=None, reason=None):
    from services.audit_engine import audit
    if deal.stage == "closed":
        return False, "Deal is already closed"
    if not can_close(kind, deal):
        stock = "Stock Received" if kind == "supplier" else "Stock Handover"
        return False, f"A Won deal can be closed once it reaches {stock}"
    # Received quantity against the PO (2026-12-26): a difference needs a reason
    diff, reason = None, (reason or "").strip()[:500]
    if kind == "supplier" and deal.stage == "received":
        from services.deal_checks import receipt_of, receipt_problem
        diff = receipt_problem(await receipt_of(db, deal))
        if diff and not reason:
            return False, f"{diff}. Enter a reason to close the deal"
    old = deal.stage
    if deal.stage == "lost" and not deal.outcome:
        deal.outcome = "lost"
    elif deal.stage == "received" and not deal.outcome:   # older deal, past Payment = Won
        deal.outcome = "won"
    deal.stage, deal.closed_at = "closed", app_now()
    db.add(_note(kind, deal, user, f"Deal closed ({(deal.outcome or '').title() or 'Closed'})"
                 + (f" — {diff}. Reason: {reason}" if diff else "")))
    await audit(db, action="CRM_DEAL_CLOSED", user=user, table_name=KINDS[kind]["table"], record_id=str(deal.id),
                old_value={"stage": old}, new_value={"stage": "closed", "outcome": deal.outcome,
                                                       **({"quantity": diff, "reason": reason} if diff else {})}, request=request)
    return True, f"{getattr(deal, KINDS[kind]['number'])} closed"


async def reopen_request(db, kind, deal, user, reason, request=None):
    from sqlalchemy import select
    from models.crm import DealReopenRequest
    from services.audit_engine import audit
    reason = (reason or "").strip()
    if not can_reopen_request(deal):
        return False, "Only a Closed deal can be reopened"
    if not reason:
        return False, "Enter the reason for reopening"
    dup = (await db.execute(select(DealReopenRequest).where(
        DealReopenRequest.deal_id == deal.id, DealReopenRequest.status == "pending"))).scalars().first()
    if dup:
        return False, "A ReOpen Request for this deal is already pending"
    number = getattr(deal, KINDS[kind]["number"])
    r = DealReopenRequest(deal_kind=kind, deal_id=deal.id, deal_number=number,
                          account_manager=getattr(deal, "assigned_to", None), reason=reason[:2000],
                          status="pending", requested_by=user.username, requested_at=app_now())
    db.add(r)
    db.add(_note(kind, deal, user, f"ReOpen Request raised — {reason[:300]}"))
    await db.flush()
    await audit(db, action="CRM_DEAL_REOPEN_REQUESTED", user=user, table_name="crm_deal_reopen_requests",
                record_id=str(r.id), new_value={"deal": number, "kind": kind, "reason": reason[:500]}, request=request)
    return True, f"ReOpen Request raised for {number}"


# ── ReOpen Request decision (2026-12-10, Pankaj) ─────────────────────────────
# Only users whose designation is CTO, CEO, VP or GM, or the Admin role, see the
# Activity Board's Deal ReOpen Request card and may Approve / Reject. Approve
# sends the deal back to the Quote stage with its Quote approvals Pending (Won /
# Lost / Closed cleared). Reject needs a reason. The request row keeps the
# decision in `status`; who decided and why are in the deal's Activity Log and
# the audit log (no schema change).
REOPEN_DESIGNATIONS = {"cto", "ceo", "vp", "gm"}


def can_decide_reopen(user) -> bool:
    role = str(getattr(getattr(user, "role", None), "value", getattr(user, "role", "")) or "").lower()
    if role == "admin":
        return True
    return (getattr(user, "designation", None) or "").strip().lower() in REOPEN_DESIGNATIONS


async def decide_reopen(db, req, decision, user, note="", request=None):
    from sqlalchemy import select
    from models.crm import CRMSourcingDeal, CRMSalesOpportunity
    from models.user import User
    from services.audit_engine import audit
    if not can_decide_reopen(user):
        return False, "Only CTO, CEO, VP, GM or Admin can decide ReOpen Requests"
    if req is None or req.status != "pending":
        return False, "This ReOpen Request is no longer pending"
    note = (note or "").strip()
    if decision == "reject" and not note:
        return False, "Enter the reason for rejecting"
    kind = req.deal_kind if req.deal_kind in KINDS else "customer"
    Model = CRMSourcingDeal if kind == "supplier" else CRMSalesOpportunity
    deal = (await db.execute(select(Model).where(Model.id == req.deal_id))).scalar_one_or_none()
    if deal is None:
        return False, "The deal no longer exists"
    number = getattr(deal, KINDS[kind]["number"])
    if decision == "approve":
        if deal.stage != "closed":
            return False, f"{number} is no longer Closed"
        _stg, stage_steps, Step = _stages(kind)
        old = {"stage": deal.stage, "outcome": deal.outcome}
        deal.stage = "quote"
        deal.outcome = None
        deal.won_at = deal.lost_at = deal.closed_at = None
        keys = [k for k, _l, t in stage_steps.get("quote", []) if t == "approval"]
        if keys:
            for s in (await db.execute(select(Step).where(Step.deal_id == deal.id, Step.step_key.in_(keys)))).scalars().all():
                s.status, s.note, s.acted_by, s.acted_at = "pending", None, None, None
        from services.deal_checks import unlock_quote
        await unlock_quote(db, kind, deal.id)
        req.status = "approved"
        db.add(_note(kind, deal, user, "ReOpen Request approved — deal back to Quote (approvals pending)"
                     + (f": {note[:300]}" if note else "")))
        await audit(db, action="CRM_DEAL_REOPENED", user=user, table_name=KINDS[kind]["table"], record_id=str(deal.id),
                    old_value=old, new_value={"stage": "quote", "request": str(req.id), "note": note[:500] or None},
                    request=request)
        msg = f"{number} reopened — back to Quote"
    elif decision == "reject":
        req.status = "rejected"
        db.add(_note(kind, deal, user, f"ReOpen Request rejected — {note[:300]}"))
        await audit(db, action="CRM_DEAL_REOPEN_REJECTED", user=user, table_name="crm_deal_reopen_requests",
                    record_id=str(req.id), new_value={"deal": number, "reason": note[:500]}, request=request)
        msg = f"ReOpen Request for {number} rejected"
    else:
        return False, "Unknown decision"
    # tell the requester and the Account Manager
    try:
        from services.notifications import create_notification
        who = {u for u in (req.requested_by, req.account_manager) if u and u != user.username}
        if who:
            for u in (await db.execute(select(User).where(User.username.in_(who)))).scalars().all():
                await create_notification(
                    db, user_id=u.id, copies=False,
                    title=("Deal reopened" if decision == "approve" else "ReOpen Request rejected"),
                    message=(f"{number} was reopened by {user.full_name or user.username} and is back at Quote."
                             if decision == "approve" else
                             f"{user.full_name or user.username} rejected the ReOpen Request for {number}: {note[:200]}"),
                    notification_type=("success" if decision == "approve" else "warning"))
    except Exception:
        pass
    return True, msg
