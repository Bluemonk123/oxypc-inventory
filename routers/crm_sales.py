"""CRM Sales Opportunities router — sales pipeline from enquiry to invoice."""
import os
import uuid as _uuid
from datetime import datetime
from utils.timezone import app_now
from config import UPLOADS_DIR
from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from templates_config import templates
from database import get_db
from auth.dependencies import get_current_user, verify_csrf, require_module_perm
from models.user import User, UserRole
from models.crm import (
    CRMContact, CRMSalesOpportunity, CRMActivity, CRMQuote,
    BUYER_TYPES, MATERIAL_TYPES, SALES_STAGES, PRIORITIES, GRADES,
    CRMSalesStep, SALES_STAGE_STEPS, SALES_STEP_INDEX,
)
from models.sales import Sale
from models.device import Device
from models.lot import Lot

from services.crm_team import team_modal_context as _team_modal_ctx   # Team Mapping Edit (2026-11-11)

router = APIRouter(prefix="/crm/sales", tags=["crm-sales"], dependencies=[Depends(verify_csrf)])


async def _next_opp_number(db: AsyncSession) -> str:
    """Customer Deal ID CUST-DEAL-<MMYYYY><NNNN> (2026-11-10, was OPP-<year>-<n>)."""
    from utils.quote_numbers import next_monthly_number, CUSTOMER_DEAL_BASE
    return await next_monthly_number(db, CRMSalesOpportunity.opp_number, CUSTOMER_DEAL_BASE, app_now().date())


# ── LIST ─────────────────────────────────────────────────────────────────────

@router.post("/targets")
async def save_sales_targets(request: Request, db: AsyncSession = Depends(get_db),
                             current_user: User = Depends(get_current_user)):
    """CRM Sales -> Monthly target -> Set targets (2026-11-14, Pankaj): won value
    each owner should reach in a month, kept in app_settings ("crm_sales_targets",
    JSON {username: amount}). Needs Customer Deals Pricing Add (2026-12-14; was
    Pricing View, which let a view-only user change targets)."""
    import json
    from models.settings import AppSetting
    from services.crm_dash import SALES_TARGET_KEY
    from templates_config import _can
    if not _can(current_user, "crm_sales_opp", "pricing_add"):
        return RedirectResponse("/crm/sales?error=Not+allowed", status_code=303)
    form = await request.form()
    data = {}
    for k, v in form.multi_items():
        if k.startswith("t_"):
            v = (v or "").strip().replace(",", "")
            if v.replace(".", "", 1).isdigit() and float(v) > 0:
                data[k[2:][:50]] = round(float(v), 2)
    row = (await db.execute(select(AppSetting).where(AppSetting.key == SALES_TARGET_KEY))).scalar_one_or_none()
    old = row.value if row else None
    if row:
        row.value = json.dumps(data); row.updated_by = current_user.username
    else:
        db.add(AppSetting(key=SALES_TARGET_KEY, value=json.dumps(data), description="CRM Sales monthly targets",
                          updated_by=current_user.username))
    from services.audit_engine import audit
    await audit(db, "CRM_SALES_TARGETS_SET", user=current_user, table_name="app_settings", record_id=SALES_TARGET_KEY,
                old_value={"value": old}, new_value={"value": json.dumps(data)}, request=request)
    await db.commit()
    return RedirectResponse("/crm/sales?success=Targets+saved", status_code=303)


@router.get("", response_class=HTMLResponse)
async def list_opportunities(
    request: Request,
    q: str = Query(default=""),
    stage: str = Query(default=""),
    buyer_type: str = Query(default=""),
    priority: str = Query(default=""),
    assigned: str = Query(default=""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    query = select(CRMSalesOpportunity)
    if q:
        query = query.where(CRMSalesOpportunity.title.ilike(f"%{q}%"))
    if stage:
        query = query.where(CRMSalesOpportunity.stage == stage)
    if buyer_type:
        query = query.where(CRMSalesOpportunity.buyer_type == buyer_type)
    if priority:
        query = query.where(CRMSalesOpportunity.priority == priority)
    if assigned:
        query = query.where(CRMSalesOpportunity.assigned_to == assigned)
    elif current_user.role in (UserRole.sales, UserRole.telecaller):
        query = query.where(CRMSalesOpportunity.assigned_to == current_user.username)

    result = await db.execute(query.order_by(CRMSalesOpportunity.created_at.desc()))
    opps = result.scalars().all()

    open_opps = [o for o in opps if o.stage not in ("won", "lost", "closed")]
    pipeline_value = sum(float(o.estimated_value or 0) for o in open_opps)

    now = app_now()
    overdue_r = await db.execute(
        select(func.count(CRMActivity.id)).where(
            CRMActivity.deal_type == "sales",
            CRMActivity.followup_done == False,
            CRMActivity.next_followup <= now,
        )
    )
    overdue_count = overdue_r.scalar() or 0

    contact_ids = list({o.contact_id for o in opps if o.contact_id})
    contacts_map = {}
    if contact_ids:
        cr = await db.execute(select(CRMContact).where(CRMContact.id.in_(contact_ids)))
        for c in cr.scalars().all():
            contacts_map[str(c.id)] = c

    # ── Lot behind each Buyer Deal that came from a won bid ─────────────────
    # The opportunity has no lot FK — Mark Won only puts the lot number in the
    # title — so resolve it through the winning bid that created it.
    from models.partner import PartnerBid
    from models.lot import Lot

    opp_lots = {}
    opp_ids = [o.id for o in opps]
    if opp_ids:
        won_bids = (await db.execute(
            select(PartnerBid).where(
                PartnerBid.opportunity_id.in_(opp_ids),
                PartnerBid.lot_id.isnot(None),
            )
        )).scalars().all()
        if won_bids:
            lots_map = {l.id: l for l in (await db.execute(select(Lot).where(
                Lot.id.in_({b.lot_id for b in won_bids})))).scalars().all()}
            for b in won_bids:
                lot = lots_map.get(b.lot_id)
                if lot:
                    opp_lots[str(b.opportunity_id)] = {
                        "lot_id": str(lot.id), "lot_number": lot.lot_number,
                    }

    from services.doc_downloads import sales_downloads   # Download column (2026-11-10)
    downloads = await sales_downloads(db, opps)
    # Option C dashboard (2026-11-14, Pankaj) — services/crm_dash.py.
    dash_kpis, dash_top, dash_bottom, sales_targets, target_owners = [], [], [], {}, []
    try:
        from services.crm_dash import build_sales
        from templates_config import _can
        dash_kpis, dash_top, dash_bottom, sales_targets, target_owners = await build_sales(
            db, current_user, _can(current_user, "crm_sales_opp", "pricing"))
    except Exception:
        import logging
        logging.getLogger(__name__).exception("CRM Sales dashboard failed")
        from utils.db_safe import rollback_keep_user
        await rollback_keep_user(db, current_user)
    return templates.TemplateResponse("crm/sales/list.html", {
        "request": request, "current_user": current_user, "downloads": downloads,
        "dash_kpis": dash_kpis, "dash_top": dash_top, "dash_bottom": dash_bottom,
        "sales_targets": sales_targets, "target_owners": target_owners,
        "opps": opps, "contacts_map": contacts_map, "opp_lots": opp_lots,
        "pipeline_value": pipeline_value, "overdue_count": overdue_count,
        "q": q, "stage": stage, "buyer_type": buyer_type,
        "priority": priority, "assigned": assigned,
        "sales_stages": SALES_STAGES, "buyer_types": BUYER_TYPES,
        "stage_labels": dict(SALES_STAGES), "priorities": PRIORITIES,
    })


# ── NEW ───────────────────────────────────────────────────────────────────────

@router.get("/new", response_class=HTMLResponse)
async def new_opp_form(
    request: Request,
    contact_id: str = Query(default=""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    contacts_r = await db.execute(
        select(CRMContact)
        .where(CRMContact.status == "active", CRMContact.contact_type.in_(["buyer", "both"]))
        .order_by(CRMContact.company_name)
    )
    contacts = contacts_r.scalars().all()
    return templates.TemplateResponse("crm/sales/form.html", {
        "request": request, "current_user": current_user,
        "opp": None, "contacts": contacts, "preselect": contact_id,
        "buyer_types": BUYER_TYPES, "material_types": MATERIAL_TYPES,
        "grades": GRADES, "priorities": PRIORITIES,
    })


@router.post("/new")
async def create_opp(
    request: Request,
    title:               str = Form(...),
    contact_id:          str = Form(default=None),
    buyer_type:          str = Form(default=None),
    device_type:         str = Form(default=None),
    required_qty:        str = Form(default=None),
    material_type:       str = Form(default=None),
    grade_required:      str = Form(default=None),
    budget_per_unit:     str = Form(default=None),
    estimated_value:     str = Form(default=None),
    cost_total:          str = Form(default=None),   # Our Cost (2026-12-26)
    expected_close_date: str = Form(default=None),
    gtm: str = Form(default=""),                     # GTM (2026-12-09): Master Data "crm_gtm"
    oem: str = Form(default=""),                     # OEM (2026-12-09): Master Data Device Brands
    priority:            str = Form(default="medium"),
    assigned_to:         str = Form(default=None),
    notes:               str = Form(default=None),
    from_entity:         str = Form(default=""),
    product_records:     UploadFile = File(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _perm: User = Depends(require_module_perm("crm_sales_opp", "add")),
):
    def _n(v): return float(v) if v and v.strip() else None
    def _i(v): return int(v) if v and v.strip() else None
    def _d(v):
        if v and v.strip():
            try: return datetime.strptime(v.strip(), "%Y-%m-%d").date()
            except: return None
        return None

    # Save uploaded product records file if provided
    saved_filename = None
    if product_records and product_records.filename:
        ext = os.path.splitext(product_records.filename)[1].lower()
        if ext in (".xls", ".xlsx", ".csv"):
            safe_name = f"{_uuid.uuid4().hex}{ext}"
            uploads_dir = os.path.join(UPLOADS_DIR, "crm")
            os.makedirs(uploads_dir, exist_ok=True)
            dest = os.path.join(uploads_dir, safe_name)
            content = await product_records.read()
            with open(dest, "wb") as f:
                f.write(content)
            saved_filename = safe_name

    from services.deal_checks import missing_fields   # Closing date + OEM (2026-12-25)
    _miss = missing_fields(_d(expected_close_date), oem)
    if _miss:
        from urllib.parse import quote_plus
        return RedirectResponse(url="/crm/sales/new?error=" + quote_plus(_miss) + (f"&contact_id={contact_id}" if contact_id else ""), status_code=302)
    qty = _i(required_qty)
    from utils.price_export import can_add_prices as _cap   # Pricing Add (2026-11-03)
    if not _cap(current_user, 'crm_sales_opp'):
        budget_per_unit = estimated_value = cost_total = None
    bpu = _n(budget_per_unit)
    est = _n(estimated_value) or (round(qty * bpu, 2) if qty and bpu else None)

    opp_number = await _next_opp_number(db)
    from utils.master_data import clean_from_entity
    opp = CRMSalesOpportunity(
        opp_number=opp_number,
        from_entity=await clean_from_entity(db, from_entity),
        contact_id=contact_id or None,
        title=title,
        buyer_type=buyer_type or None,
        device_type=device_type or None,
        required_qty=qty,
        material_type=material_type or None,
        grade_required=grade_required or None,
        budget_per_unit=bpu,
        estimated_value=est, cost_total=_n(cost_total),
        expected_close_date=_d(expected_close_date),
        gtm=(gtm or "").strip()[:100] or None,
        oem=(oem or "").strip()[:100] or None,
        priority=priority,
        assigned_to=assigned_to or current_user.username,
        notes=notes or None,
        product_records_file=saved_filename,
        created_by=current_user.username,
        # 2026-11-10: Lead Generated is done on creation; Pricing Added too when
        # a price was entered here (deal opens at Contacted), else it opens at Pricing Added.
        stage="contacted" if (bpu or est) else "pricing",
    )
    db.add(opp)
    await db.flush()
    if bpu or est:   # Pricing entered on the Add page -> "Pricing Added" (2026-11-10)
        from services.deal_pricing import record_pricing_saved
        await record_pricing_saved(db, CRMSalesStep, opp, current_user, prices_changed=False)
    from services.audit_engine import audit
    await audit(db, action="CRM_SALES_DEAL_CREATED", user=current_user,
                table_name="crm_sales_opportunities", record_id=str(opp.id),
                new_value={"opp_number": opp.opp_number, "title": opp.title}, request=request)
    await db.commit()
    return RedirectResponse(url=f"/crm/sales/{opp.id}?success=Opportunity+created", status_code=302)


# ── DETAIL ────────────────────────────────────────────────────────────────────

@router.get("/{opp_id}", response_class=HTMLResponse)
async def opp_detail(
    request: Request,
    opp_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(select(CRMSalesOpportunity).where(CRMSalesOpportunity.id == opp_id))
    opp = result.scalar_one_or_none()
    if not opp:
        return RedirectResponse(url="/crm/sales?error=Opportunity+not+found", status_code=302)

    contact = None
    if opp.contact_id:
        cr = await db.execute(select(CRMContact).where(CRMContact.id == opp.contact_id))
        contact = cr.scalar_one_or_none()

    quote = None
    if opp.quote_id:
        qr = await db.execute(select(CRMQuote).where(CRMQuote.id == opp.quote_id))
        quote = qr.scalar_one_or_none()

    # The lot this deal came from — the same one Create Quote reads its line
    # items out of, so the page shows the source the quote will use.
    from services.opportunity_lot import lot_for_opportunity
    lot = await lot_for_opportunity(db, opp.id)

    # Quotes Generated — every quote raised against this deal. Keyed off the
    # opportunity, plus this deal's own quote_id, so a quote linked before the
    # opportunity_id was recorded still shows up.
    from routers.crm_quotes import quote_summary_rows, active_terms_by_type
    from sqlalchemy import or_ as _orq
    _qc = [CRMQuote.opportunity_id == opp.id] + ([CRMQuote.id == opp.quote_id] if opp.quote_id else [])
    deal_quotes = (await db.execute(
        select(CRMQuote).where(_orq(*_qc)).order_by(CRMQuote.created_at.desc())
    )).scalars().all()
    quote_rows = await quote_summary_rows(db, deal_quotes)
    # Sales Orders raised from this deal's approved quotations (2026-11-01)
    from models.crm import CRMSalesOrder
    from sqlalchemy.orm import selectinload as _sil
    deal_sales_orders = (await db.execute(
        select(CRMSalesOrder).options(_sil(CRMSalesOrder.quote), _sil(CRMSalesOrder.items))
        .where(CRMSalesOrder.deal_id == opp.id)
        .order_by(CRMSalesOrder.created_at.desc())
    )).scalars().all()
    from models.crm import CustomerReceipt as _CR
    from sqlalchemy import or_ as _or
    _so_ids = [s.id for s in deal_sales_orders]
    _conds = [_CR.opportunity_id == opp.id] + ([_CR.so_id.in_(_so_ids)] if _so_ids else [])
    deal_receipts = (await db.execute(
        select(_CR).where(_or(*_conds)).order_by(_CR.created_at.desc())
    )).scalars().all()
    terms_by_type = await active_terms_by_type(db)
    from models.company import Company
    companies = (await db.execute(
        select(Company).where(Company.is_active == True).order_by(Company.company_name)
    )).scalars().all()

    acts_r = await db.execute(
        select(CRMActivity)
        .where(CRMActivity.deal_id == opp.id, CRMActivity.deal_type == "sales")
        .order_by(CRMActivity.activity_date.desc())
    )
    activities = acts_r.scalars().all()

    next_fu = next((a for a in activities if not a.followup_done and a.next_followup), None)

    stage_list = list(enumerate(SALES_STAGES))
    current_idx = next((i for i, (v, _) in stage_list if v == opp.stage), 0)
    if opp.stage == "won":   # closed under the old flow, when Won was the last stage (2026-12-08)
        current_idx = len(stage_list) - 1
    # Stage Progress (2026-10-27, same layout as Sourcing Deals): latest
    # logged contact under Contacted, and the stage Next Stage moves to.
    last_contact = next((a for a in activities if a.activity_type != "note"), None)
    step_rows = (await db.execute(
        select(CRMSalesStep).where(CRMSalesStep.deal_id == opp.id))).scalars().all()
    steps = {r.step_key: r for r in step_rows}
    latest_quote = deal_quotes[0] if deal_quotes else None
    staff = (await db.execute(
        select(User).where(User.status == True).order_by(User.full_name)  # noqa: E712
    )).scalars().all()
    user_names = {u.username: (u.full_name or u.username) for u in staff}
    open_keys = [k for k, _ in SALES_STAGES if k not in ("won", "lost", "closed")]
    next_stage = None
    if opp.stage in open_keys and opp.stage != open_keys[-1]:
        next_stage = open_keys[open_keys.index(opp.stage) + 1]
    if next_stage == "payment" and opp.outcome != "won":   # Mark WON / LOST first (2026-12-08)
        next_stage = None
    # Won / Lost / Close Deal / ReOpen Request buttons (2026-12-08, Pankaj)
    from services.deal_close import can_decide as _dc_dec, can_close as _dc_close, can_reopen_request as _dc_ro
    from models.crm import DealReopenRequest as _DRR
    dc = {"decide": _dc_dec("customer", opp), "close": _dc_close("customer", opp), "reopen": _dc_ro(opp),
          "reopen_pending": bool((await db.execute(select(_DRR.id).where(
              _DRR.deal_id == opp.id, _DRR.status == "pending"))).first())}

    from services.record_history import record_history   # History card (2026-11-09)
    _history = await record_history(db, opp.id)
    from services.deal_checks import page_checks   # Checks between stages (2026-12-25)
    _checks = await page_checks(db, "customer", opp, next_stage, dc["decide"])
    # Booking/Bidding Details card (2026-11-15): deals opened from the partner portal
    _partner_origin = None
    try:
        from services.partner_deals import deal_partner_origin
        async with db.begin_nested():
            _partner_origin = await deal_partner_origin(db, opp)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Booking/Bidding Details failed for %s", opp.id)
    return templates.TemplateResponse("crm/sales/detail.html", {
        "history": _history, "checks": _checks, "partner_origin": _partner_origin,
        "request": request, "current_user": current_user,
        "opp": opp, "contact": contact, "quote": quote, "activities": activities,
        "lot": lot,
        "quote_rows": quote_rows, "terms_by_type": terms_by_type,
        "deal_sales_orders": deal_sales_orders,
        "deal_receipts": deal_receipts,
        "companies": companies,
        "next_fu": next_fu,
        "sales_stages": SALES_STAGES, "stage_list": stage_list, "current_idx": current_idx,
        "stage_labels": dict(SALES_STAGES), "last_contact": last_contact, "next_stage": next_stage, "dc": dc,
        "last_open_stage": open_keys[-1],
        "stage_steps": SALES_STAGE_STEPS, "steps": steps, "latest_quote": latest_quote,
        "staff": staff, "user_names": user_names,
        "buyer_map": dict(BUYER_TYPES), "material_map": dict(MATERIAL_TYPES),
        "material_types": MATERIAL_TYPES, "grades": GRADES,   # Pricing card (2026-11-10)
        "deal_team": await _deal_team(db, opp.contact_id),
        **(await _team_modal_ctx(db, opp.contact_id)),   # Team Mapping Edit (2026-11-11)    # Team Mapping section (2026-11-10)
        "now": app_now(),
    })


# ── MOVE STAGE ────────────────────────────────────────────────────────────────

@router.post("/{opp_id}/stage")
async def move_stage(
    request: Request,
    opp_id: str,
    new_stage: str = Form(...),
    win_loss_reason: str = Form(default=None),
    override_reason: str = Form(default=""),   # admin going ahead (2026-12-25)
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(select(CRMSalesOpportunity).where(CRMSalesOpportunity.id == opp_id))
    opp = result.scalar_one_or_none()
    if not opp:
        return RedirectResponse(url="/crm/sales?error=Not+found", status_code=302)
    # Mark WON / LOST (2026-12-08, Pankaj): decided before Payment — services/deal_close.py
    if new_stage in ("won", "lost", "closed"):
        from urllib.parse import quote_plus
        if new_stage == "closed":
            ok, msg = False, "Use Close Deal to close this deal"
        else:
            from services.deal_close import mark
            ok, msg = await mark(db, "customer", opp, new_stage, current_user, win_loss_reason, request, override_reason)
            if ok:
                await db.commit()
        return RedirectResponse(url=f"/crm/sales/{opp_id}?{'success' if ok else 'error'}={quote_plus(msg)}", status_code=302)
    # One stage forward at a time, with its approvals done (2026-12-25); an admin may go ahead with a reason
    from services.deal_checks import next_problems, stop_message, may_override
    from services.stage_advance import payment_blocked
    _order = [k for k, _ in SALES_STAGES if k not in ("won", "lost", "closed")]
    if new_stage not in _order or opp.stage not in _order:
        return _back(opp_id, "This stage move is not possible", ok=False)
    if payment_blocked(opp, new_stage):
        return _back(opp_id, "Mark the deal WON (or LOST) before Payment", ok=False)
    _problems = []
    if _order.index(new_stage) > _order.index(opp.stage):
        _problems = await next_problems(db, "customer", opp)
        if _order.index(new_stage) > _order.index(opp.stage) + 1:
            _problems.append("Stages in between would be skipped")
    if _problems and not may_override(current_user, override_reason):
        return _back(opp_id, stop_message(_problems, current_user), ok=False)
    _old_stage = opp.stage
    opp.stage = new_stage
    if win_loss_reason:
        opp.win_loss_reason = win_loss_reason
    activity = CRMActivity(
        contact_id=opp.contact_id, deal_id=opp.id, deal_type="sales",
        activity_type="note",
        summary=f"Stage moved to: {dict(SALES_STAGES).get(new_stage, new_stage)}" + (f" — by admin without: {'; '.join(_problems)}. Reason: {override_reason.strip()[:500]}" if _problems else ""),
        performed_by=current_user.username, outcome="done",
    )
    db.add(activity)
    from services.audit_engine import audit
    await audit(db, action="CRM_SALES_STAGE_MOVED", user=current_user,
                table_name="crm_sales_opportunities", record_id=str(opp.id),
                old_value={"stage": _old_stage},
                new_value={"stage": new_stage, "win_loss_reason": opp.win_loss_reason}, request=request)
    await db.commit()
    return RedirectResponse(url=f"/crm/sales/{opp_id}?success=Stage+updated", status_code=302)


# ── CLOSE DEAL / REOPEN REQUEST (2026-12-08, Pankaj) — services/deal_close.py ──

def _sback(opp_id, msg, ok=True):
    from urllib.parse import quote_plus
    return RedirectResponse(url=f"/crm/sales/{opp_id}?{'success' if ok else 'error'}={quote_plus(msg)}", status_code=302)


@router.post("/{opp_id}/close")
async def close_opp(request: Request, opp_id: str, db: AsyncSession = Depends(get_db),
                    current_user: User = Depends(get_current_user)):
    from services.deal_close import close
    opp = (await db.execute(select(CRMSalesOpportunity).where(CRMSalesOpportunity.id == opp_id))).scalar_one_or_none()
    if not opp:
        return RedirectResponse(url="/crm/sales?error=Not+found", status_code=302)
    ok, msg = await close(db, "customer", opp, current_user, request)
    if ok:
        await db.commit()
    return _sback(opp_id, msg, ok)


@router.post("/{opp_id}/reopen-request")
async def reopen_request_opp(request: Request, opp_id: str, reason: str = Form(default=""),
                             db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    from services.deal_close import reopen_request
    opp = (await db.execute(select(CRMSalesOpportunity).where(CRMSalesOpportunity.id == opp_id))).scalar_one_or_none()
    if not opp:
        return RedirectResponse(url="/crm/sales?error=Not+found", status_code=302)
    ok, msg = await reopen_request(db, "customer", opp, current_user, reason, request)
    if ok:
        await db.commit()
    return _sback(opp_id, msg, ok)


# ── STAGE PROGRESS ITEMS (2026-10-27, same as Sourcing Deals) ────────────────

STEP_FILE_EXTS = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif",
                  ".xlsx", ".xls", ".csv", ".doc", ".docx"}
STEP_FILE_MAX_BYTES = 20 * 1024 * 1024


def _back(opp_id, msg, ok=True):
    from urllib.parse import quote_plus
    return RedirectResponse(url=f"/crm/sales/{opp_id}?{'success' if ok else 'error'}={quote_plus(msg)}",
                            status_code=302)


async def _opp_and_step(db, opp_id: str, step_key: str):
    opp = (await db.execute(
        select(CRMSalesOpportunity).where(CRMSalesOpportunity.id == opp_id))).scalar_one_or_none()
    if not opp or step_key not in SALES_STEP_INDEX:
        return opp, None
    step = (await db.execute(select(CRMSalesStep).where(
        CRMSalesStep.deal_id == opp.id, CRMSalesStep.step_key == step_key))).scalar_one_or_none()
    return opp, step


def _stage_label(stage):
    return "Documents" if stage == "documents" else dict(SALES_STAGES).get(stage, stage)


def _note(opp, user, text):
    return CRMActivity(contact_id=opp.contact_id, deal_id=opp.id, deal_type="sales",
                       activity_type="note", summary=text, performed_by=user.username, outcome="done")


@router.post("/{opp_id}/steps/{step_key}/assign")
async def assign_step(
    request: Request, opp_id: str, step_key: str,
    username: str = Form(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """User icon on a Stage Progress item: assign a user or an approver; the
    assignee gets a bell notification."""
    from services.audit_engine import audit
    opp, step = await _opp_and_step(db, opp_id, step_key)
    if not opp or step_key not in SALES_STEP_INDEX:
        return _back(opp_id, "Step not found", ok=False)
    stage, label, kind = SALES_STEP_INDEX[step_key]
    if kind == "file":
        return _back(opp_id, "This item takes a file, not a user", ok=False)
    user = (await db.execute(select(User).where(User.username == username.strip(),
                                                User.status == True))).scalar_one_or_none()  # noqa: E712
    if not user:
        return _back(opp_id, "Select an active user", ok=False)
    if kind == "approval":   # nobody approves their own work (2026-12-25)
        from services.deal_checks import own_work, not_required, NOT_REQUIRED
        if await not_required(db, "customer", opp, step_key):
            return _back(opp_id, NOT_REQUIRED, ok=False)
        _own = await own_work(db, "customer", opp, step_key, user.username)
        if _own:
            return _back(opp_id, f"{user.full_name or user.username} {_own} — choose another approver", ok=False)
    old = {"assigned_to": step.assigned_to, "status": step.status} if step else None
    if not step:
        step = CRMSalesStep(deal_id=opp.id, stage=stage, step_key=step_key, created_by=current_user.username)
        db.add(step)
    step.assigned_to = user.username
    step.status = "pending" if kind == "approval" else "done"
    step.acted_by = None if kind == "approval" else current_user.username
    step.acted_at = None if kind == "approval" else app_now()
    step.note = None
    who = user.full_name or user.username
    db.add(_note(opp, current_user, f"{_stage_label(stage)} — {label}: assigned to {who}"))
    await audit(db, action="CRM_SALES_STEP_ASSIGNED", user=current_user, table_name="crm_sales_steps",
                record_id=str(opp.id), old_value=old,
                new_value={"step": step_key, "assigned_to": user.username}, request=request)
    await db.commit()
    from services.notifications import create_notification
    what = f"{label} approval" if kind == "approval" else label
    await create_notification(
        db, user_id=user.id, notification_type="info",
        title=f"{opp.opp_number}: {_stage_label(stage)} — {what}",
        message=f"{current_user.full_name or current_user.username} assigned you to {what} "
                f"on Buyer Deal {opp.opp_number} ({opp.title[:80]}).")
    return _back(opp_id, f"{label} assigned to {who}")


@router.post("/{opp_id}/steps/{step_key}/decide")
async def decide_step(
    request: Request, opp_id: str, step_key: str,
    decision: str = Form(...),
    note: str = Form(default=""),
    return_to: str = Form(default=""),   # Activity Board approvals tabs (2026-11-10)
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Approve / Reject — only the assigned approver or an admin. A rejected
    Negotiation Level 1 sends the deal back to Pricing Approval
    (services/deal_pricing.py)."""
    from services.audit_engine import audit
    from services.deal_pricing import on_step_decided, safe_return, back_to
    _ret = safe_return(return_to)
    _bk = (lambda _id, msg, ok=True: back_to(_ret, msg, ok)) if _ret else _back
    opp, step = await _opp_and_step(db, opp_id, step_key)
    if not opp or not step or SALES_STEP_INDEX[step_key][2] != "approval":
        return _bk(opp_id, "Approval not found", ok=False)
    role = getattr(current_user.role, "value", current_user.role)
    if step.assigned_to != current_user.username and role != "admin":
        return _bk(opp_id, "Only the assigned approver can approve or reject", ok=False)
    if decision not in ("approved", "rejected"):
        return _bk(opp_id, "Choose Approve or Reject", ok=False)
    from services.deal_checks import not_required, NOT_REQUIRED
    if await not_required(db, "customer", opp, step_key):
        return _bk(opp_id, NOT_REQUIRED, ok=False)
    _override = None
    if decision == "approved":   # own work, supplier KYC (2026-12-25)
        from services.deal_checks import approve_stop
        _stop, _override = await approve_stop(db, "customer", opp, step_key, current_user, note)
        if _stop:
            return _bk(opp_id, _stop, ok=False)
    old = {"status": step.status, "note": step.note}
    step.status = decision
    step.note = (note or "").strip() or None
    step.acted_by = current_user.username
    step.acted_at = app_now()
    stage, label, _k = SALES_STEP_INDEX[step_key]
    db.add(_note(opp, current_user, f"{_stage_label(stage)} — {label}: {decision.title()}"
                                    + (f" — {step.note}" if step.note else "")
                                     + (f" ({_override})" if _override else "")))
    await audit(db, action="CRM_SALES_STEP_DECIDED", user=current_user, table_name="crm_sales_steps",
                record_id=str(opp.id), old_value=old,
                new_value={"step": step_key, "status": decision, "note": step.note}, request=request)
    so_msg = ""
    moved = await on_step_decided(db, CRMSalesStep, opp, step_key, decision, current_user)
    if moved:
        db.add(_note(opp, current_user, "Negotiation rejected — deal moved back to Pricing Approval"))
        so_msg = " — back to Pricing Approval"
    # Quote approved (Level 1, and Level 2 when the margin asks for it): the quote is locked (2026-12-25)
    from services.deal_checks import QUOTE_KEYS, approval_problems, lock_quote
    _stage_ok = decision == "approved" and not await approval_problems(db, "customer", opp, stage)
    _quote_ok = step_key in QUOTE_KEYS and _stage_ok
    if _quote_ok:
        await lock_quote(db, "customer", opp, current_user, request)
    # Approved on the Activity Board and every level of the stage approved ->
    # the stage is Done and the deal moves on (2026-11-11)
    if _ret and decision == "approved":
        from services.stage_advance import advance
        _stage = SALES_STEP_INDEX.get(step_key, (None,))[0]
        if _stage and _stage_ok:
            _mv = advance(opp, _stage, SALES_STAGES)
            if _mv:
                db.add(_note(opp, current_user, f"Stage moved to: {dict(SALES_STAGES).get(_mv[1], _mv[1])} (approved on Activity Board)"))
                from services.stage_advance import reopen_approvals
                if await reopen_approvals(db, CRMSalesStep, opp.id, _mv[1], SALES_STAGE_STEPS):
                    db.add(_note(opp, current_user, f"{dict(SALES_STAGES).get(_mv[1], _mv[1])} approvals reset to Pending — approve again"))
                so_msg = f" — moved to {dict(SALES_STAGES).get(_mv[1], _mv[1])}"
    # Sales Order once every needed quote level has approved, in either order
    # (Level 2 only when the margin asks for it, 2026-12-25)
    if _quote_ok:
        from services.sales_orders import create_sales_order_from_deal
        so = await create_sales_order_from_deal(db, opp, current_user, request)
        if so:
            so_msg = f" — Sales Order {so.so_number} created"
    await db.commit()
    return _bk(opp_id, f"{label} {decision}{so_msg}")


@router.post("/{opp_id}/steps/{step_key}/attach")
async def attach_step_file(
    request: Request, opp_id: str, step_key: str,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Attach a document (stage files and the Deal Info Upload section). PDF /
    image / Excel / Word, up to 20 MB; replaces the item's earlier file."""
    from services.audit_engine import audit
    opp, step = await _opp_and_step(db, opp_id, step_key)
    if not opp or step_key not in SALES_STEP_INDEX or SALES_STEP_INDEX[step_key][2] != "file":
        return _back(opp_id, "Document item not found", ok=False)
    if not file or not file.filename:
        return _back(opp_id, "No file selected", ok=False)
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in STEP_FILE_EXTS:
        return _back(opp_id, "Allowed files: PDF, image, Excel or Word", ok=False)
    content = await file.read()
    if len(content) > STEP_FILE_MAX_BYTES:
        return _back(opp_id, "File is larger than 20 MB", ok=False)
    safe_name = f"{_uuid.uuid4().hex}{ext}"
    uploads_dir = os.path.join(UPLOADS_DIR, "crm")
    os.makedirs(uploads_dir, exist_ok=True)
    with open(os.path.join(uploads_dir, safe_name), "wb") as f:
        f.write(content)
    stage, label, _k = SALES_STEP_INDEX[step_key]
    old = {"file_path": step.file_path} if step else None
    if not step:
        step = CRMSalesStep(deal_id=opp.id, stage=stage, step_key=step_key, created_by=current_user.username)
        db.add(step)
    step.file_path = safe_name
    step.status = "done"
    step.acted_by = current_user.username
    step.acted_at = app_now()
    db.add(_note(opp, current_user, f"{_stage_label(stage)} — {label} attached ({file.filename[:120]})"))
    await audit(db, action="CRM_SALES_STEP_FILE", user=current_user, table_name="crm_sales_steps",
                record_id=str(opp.id), old_value=old,
                new_value={"step": step_key, "file_path": safe_name, "original": file.filename[:200]},
                request=request)
    await db.commit()
    return _back(opp_id, f"{label} attached")


@router.post("/{opp_id}/next-stage")
async def next_stage(
    request: Request,
    opp_id: str,
    outcome: str = Form(default=""),
    override_reason: str = Form(default=""),   # admin going ahead (2026-12-25)
    win_loss_reason: str = Form(default=""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Next Stage (2026-10-27, same as Sourcing Deals): one stage on, never
    blocked. From the last open stage (Payment Received) it closes the deal
    as Won or Lost with a reason. Audit-logged and noted in the Activity Log."""
    from urllib.parse import quote_plus
    from services.audit_engine import audit
    opp = (await db.execute(
        select(CRMSalesOpportunity).where(CRMSalesOpportunity.id == opp_id))).scalar_one_or_none()
    if not opp:
        return RedirectResponse(url="/crm/sales?error=Not+found", status_code=302)
    back = lambda m, ok=True: RedirectResponse(
        url=f"/crm/sales/{opp_id}?{'success' if ok else 'error'}={quote_plus(m)}", status_code=302)
    order = [k for k, _ in SALES_STAGES if k not in ("won", "lost", "closed")]
    if opp.stage in ("won", "lost", "closed"):
        return back("Deal is already closed", ok=False)
    # 2026-12-08 (Pankaj): Stock Handover is the last stage in the flow — Close Deal
    # closes it; Payment is entered only once the deal is marked Won.
    if opp.stage == order[-1]:
        return back("Use Close Deal to close this deal", ok=False)
    cur = order.index(opp.stage) if opp.stage in order else 0
    new = order[cur + 1]
    from services.stage_advance import payment_blocked
    if payment_blocked(opp, new):
        return back("Mark the deal WON (or LOST) before Payment", ok=False)
    # Approvals of this stage first (2026-12-25); an admin may go ahead with a reason
    from services.deal_checks import next_problems, stop_message, may_override
    problems = await next_problems(db, "customer", opp)
    if problems and not may_override(current_user, override_reason):
        return _back(opp_id, stop_message(problems, current_user), ok=False)
    old = opp.stage
    opp.stage = new
    labels = dict(SALES_STAGES)
    text = f"Stage moved to: {labels.get(new, new)}"
    # entering a stage asks its approvals again (2026-11-11)
    from services.stage_advance import reopen_approvals
    from models.crm import SALES_STAGE_STEPS as _SSS
    if new not in ("won", "lost", "closed") and await reopen_approvals(db, CRMSalesStep, opp.id, new, _SSS):
        text += " — its approvals reset to Pending"
    if new in ("won", "lost", "closed") and opp.win_loss_reason:
        text += f" — {opp.win_loss_reason}"
    db.add(CRMActivity(contact_id=opp.contact_id, deal_id=opp.id, deal_type="sales",
                       activity_type="note", summary=text,
                       performed_by=current_user.username, outcome="done"))
    await audit(db, action="CRM_SALES_NEXT_STAGE", user=current_user,
                table_name="crm_sales_opportunities", record_id=str(opp.id),
                old_value={"stage": old}, new_value={"stage": new, "win_loss_reason": opp.win_loss_reason},
                request=request)
    await db.commit()
    return back(f"Moved to {labels.get(new, new)}")


# ── EDIT ─────────────────────────────────────────────────────────────────────

@router.get("/{opp_id}/edit", response_class=HTMLResponse)
async def edit_opp_form(
    request: Request,
    opp_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(select(CRMSalesOpportunity).where(CRMSalesOpportunity.id == opp_id))
    opp = result.scalar_one_or_none()
    if not opp:
        return RedirectResponse(url="/crm/sales?error=Not+found", status_code=302)
    contacts_r = await db.execute(
        select(CRMContact)
        .where(CRMContact.status == "active", CRMContact.contact_type.in_(["buyer", "both"]))
        .order_by(CRMContact.company_name)
    )
    contacts = contacts_r.scalars().all()
    return templates.TemplateResponse("crm/sales/form.html", {
        "request": request, "current_user": current_user,
        "opp": opp, "contacts": contacts,
        "preselect": str(opp.contact_id) if opp.contact_id else "",
        "buyer_types": BUYER_TYPES, "material_types": MATERIAL_TYPES,
        "grades": GRADES, "priorities": PRIORITIES,
    })


@router.post("/{opp_id}/edit")
async def update_opp(
    request: Request,
    opp_id: str,
    title:               str = Form(...),
    contact_id:          str = Form(default=None),
    buyer_type:          str = Form(default=None),
    device_type:         str = Form(default=None),
    required_qty:        str = Form(default=None),
    material_type:       str = Form(default=None),
    grade_required:      str = Form(default=None),
    budget_per_unit:     str = Form(default=None),
    estimated_value:     str = Form(default=None),
    cost_total:          str = Form(default=None),   # Our Cost (2026-12-26)
    expected_close_date: str = Form(default=None),
    gtm: str = Form(default=""),                     # GTM (2026-12-09): Master Data "crm_gtm"
    oem: str = Form(default=""),                     # OEM (2026-12-09): Master Data Device Brands
    priority:            str = Form(default="medium"),
    assigned_to:         str = Form(default=None),
    notes:               str = Form(default=None),
    from_entity:         str = Form(default=""),
    product_records:     UploadFile = File(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(select(CRMSalesOpportunity).where(CRMSalesOpportunity.id == opp_id))
    opp = result.scalar_one_or_none()
    if not opp:
        return RedirectResponse(url="/crm/sales?error=Not+found", status_code=302)

    def _n(v): return float(v) if v and v.strip() else None
    def _i(v): return int(v) if v and v.strip() else None
    def _d(v):
        if v and v.strip():
            try: return datetime.strptime(v.strip(), "%Y-%m-%d").date()
            except: return None
        return None

    # Replace file if a new one is uploaded
    if product_records and product_records.filename:
        ext = os.path.splitext(product_records.filename)[1].lower()
        if ext in (".xls", ".xlsx", ".csv"):
            safe_name = f"{_uuid.uuid4().hex}{ext}"
            uploads_dir = os.path.join(UPLOADS_DIR, "crm")
            os.makedirs(uploads_dir, exist_ok=True)
            dest = os.path.join(uploads_dir, safe_name)
            content = await product_records.read()
            with open(dest, "wb") as f:
                f.write(content)
            opp.product_records_file = safe_name

    opp.title = title
    from utils.master_data import clean_from_entity
    opp.from_entity = await clean_from_entity(db, from_entity, opp.from_entity)
    opp.contact_id = contact_id or None
    opp.buyer_type = buyer_type or None
    _before = _price_snapshot(opp)
    opp.device_type = device_type or None
    opp.required_qty = _i(required_qty)
    opp.material_type = material_type or None
    opp.grade_required = grade_required or None
    from utils.price_export import price_unchanged as _pu   # Pricing Add (2026-11-03)
    if not _pu(current_user, 'crm_sales_opp', budget_per_unit):
        opp.budget_per_unit = _n(budget_per_unit)
    if not _pu(current_user, 'crm_sales_opp', estimated_value):
        opp.estimated_value = _n(estimated_value)
    if cost_total is not None and not _pu(current_user, 'crm_sales_opp', cost_total):
        opp.cost_total = _n(cost_total)
    opp.expected_close_date = _d(expected_close_date) or opp.expected_close_date   # never blanked again (2026-12-25)
    opp.gtm = (gtm or "").strip()[:100] or None
    opp.oem = (oem or "").strip()[:100] or opp.oem
    opp.priority = priority
    opp.assigned_to = assigned_to
    opp.notes = notes or None
    if _price_snapshot(opp) != _before or opp.budget_per_unit:
        from services.deal_pricing import record_pricing_saved
        await record_pricing_saved(db, CRMSalesStep, opp, current_user,
                                   prices_changed=_price_snapshot(opp) != _before)
    from services.audit_engine import audit
    await audit(db, action="CRM_SALES_DEAL_EDITED", user=current_user,
                table_name="crm_sales_opportunities", record_id=str(opp.id),
                new_value={"title": opp.title, "priority": opp.priority,
                           "assigned_to": opp.assigned_to, "from_entity": opp.from_entity}, request=request)
    await db.commit()
    return RedirectResponse(url=f"/crm/sales/{opp_id}?success=Opportunity+updated", status_code=302)


def _price_snapshot(opp):
    """The pricing values that resubmit Pricing Approval when they change."""
    f = lambda v: None if v is None else round(float(v), 2)  # noqa: E731
    return (opp.required_qty, f(opp.budget_per_unit), f(opp.estimated_value), f(opp.cost_total))


@router.post("/{opp_id}/pricing")
async def save_pricing(
    request: Request, opp_id: str,
    device_type:     str = Form(default=None),
    material_type:   str = Form(default=None),
    grade_required:  str = Form(default=None),
    required_qty:    str = Form(default=None),
    budget_per_unit: str = Form(default=None),
    estimated_value: str = Form(default=None),
    cost_total:      str = Form(default=None),   # Our Cost (2026-12-26)
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Pricing card on the deal page (2026-11-10, Pankaj): same fields as the
    Add page's Pricing card. Saving marks "Pricing Added"; a price change
    resubmits Pricing Approval to its approver (services/deal_pricing.py)."""
    opp = (await db.execute(select(CRMSalesOpportunity).where(CRMSalesOpportunity.id == opp_id))).scalar_one_or_none()
    if not opp:
        return RedirectResponse(url="/crm/sales?error=Not+found", status_code=302)

    def _n(v):
        try:
            return round(float(v), 2) if v and v.strip() else None
        except ValueError:
            return None

    def _i(v):
        try:
            return int(float(v)) if v and v.strip() else None
        except ValueError:
            return None

    before = _price_snapshot(opp)
    opp.device_type = device_type or None
    opp.material_type = material_type or None
    opp.grade_required = grade_required or None
    opp.required_qty = _i(required_qty)
    from utils.price_export import price_unchanged as _pu
    if not _pu(current_user, 'crm_sales_opp', budget_per_unit):
        opp.budget_per_unit = _n(budget_per_unit)
    # Estimated Value follows Qty x Budget Per Unit (server-side)
    if opp.budget_per_unit is not None and opp.required_qty:
        opp.estimated_value = round(float(opp.budget_per_unit) * opp.required_qty, 2)
    elif not _pu(current_user, 'crm_sales_opp', estimated_value):
        opp.estimated_value = _n(estimated_value)
    if cost_total is not None and not _pu(current_user, 'crm_sales_opp', cost_total):
        opp.cost_total = _n(cost_total)
    changed = _price_snapshot(opp) != before
    from services.deal_pricing import record_pricing_saved
    from services.audit_engine import audit
    resubmitted = await record_pricing_saved(db, CRMSalesStep, opp, current_user, prices_changed=changed)
    db.add(_note(opp, current_user, "Pricing updated" + (" — resubmitted for Pricing Approval" if resubmitted else "")))
    await audit(db, action="CRM_SALES_PRICING_SAVED", user=current_user,
                table_name="crm_sales_opportunities", record_id=str(opp.id),
                old_value={"pricing": [str(x) for x in before]},
                new_value={"pricing": [str(x) for x in _price_snapshot(opp)], "resubmitted": resubmitted},
                request=request)
    await db.commit()
    return _back(opp_id, "Pricing saved" + (" — sent for Pricing Approval again" if resubmitted else ""))


# ── LINK SALE RECORD ──────────────────────────────────────────────────────────

@router.get("/{opp_id}/link-sale", response_class=HTMLResponse)
async def link_sale_form(
    request: Request,
    opp_id: str,
    q: str = Query(default=""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(select(CRMSalesOpportunity).where(CRMSalesOpportunity.id == opp_id))
    opp = result.scalar_one_or_none()
    if not opp:
        return RedirectResponse(url="/crm/sales?error=Not+found", status_code=302)

    # already linked sale IDs
    existing_ids = set((opp.linked_sale_ids or "").split(",")) - {""}

    # fetch all sales (client-side DataTables pagination), join device + lot for context
    sale_q = (
        select(Sale, Device.barcode, Device.brand, Device.model, Device.grade, Lot.lot_number)
        .join(Device, Sale.device_id == Device.id)
        .join(Lot, Device.lot_id == Lot.id)
        .order_by(Sale.sold_at.desc())
    )
    if q:
        like = f"%{q}%"
        sale_q = sale_q.where(
            Device.barcode.ilike(like) | Device.brand.ilike(like) |
            Device.model.ilike(like) | Sale.sale_number.ilike(like)
        )
    sales_r = await db.execute(sale_q)
    sales = sales_r.all()

    return templates.TemplateResponse("crm/sales/link_sale.html", {
        "request": request, "current_user": current_user,
        "opp": opp, "sales": sales, "existing_ids": existing_ids, "q": q,
    })


@router.post("/{opp_id}/link-sale")
async def link_sale_submit(
    request: Request,
    opp_id: str,
    sale_ids: list = Form(default=[]),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(select(CRMSalesOpportunity).where(CRMSalesOpportunity.id == opp_id))
    opp = result.scalar_one_or_none()
    if not opp:
        return RedirectResponse(url="/crm/sales?error=Not+found", status_code=302)

    # merge existing + newly selected (deduplicate)
    existing = set((opp.linked_sale_ids or "").split(",")) - {""}
    merged = existing | set(sale_ids)
    opp.linked_sale_ids = ",".join(merged)

    # auto-advance stage if still early
    # 2026-10-27: new stage list — linking a sale moves an early deal to
    # Invoice / Sales Order ("invoiced" no longer exists).
    # Linking keeps the stage unless the quote is approved (2026-12-25)
    from services.deal_checks import quote_approved
    if opp.stage in ("lead", "contacted", "screening", "quote", "negotiation") and await quote_approved(db, "customer", opp):
        opp.stage = "sales_order"

    activity = CRMActivity(
        contact_id=opp.contact_id, deal_id=opp.id, deal_type="sales",
        activity_type="note",
        summary=f"Linked {len(sale_ids)} sale record(s) to opportunity.",
        performed_by=current_user.username, outcome="done",
    )
    db.add(activity)
    from services.audit_engine import audit
    await audit(db, action="CRM_SALES_SALE_LINKED", user=current_user,
                table_name="crm_sales_opportunities", record_id=str(opp.id),
                new_value={"linked": len(sale_ids), "stage": opp.stage}, request=request)
    await db.commit()
    return RedirectResponse(url=f"/crm/sales/{opp_id}?success=Sale+records+linked", status_code=302)


async def _deal_team(db, contact_id):
    from services.crm_team import deal_team
    return await deal_team(db, contact_id)
