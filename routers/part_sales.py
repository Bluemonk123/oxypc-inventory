"""
Spare-part sales chain.

Pages:
  /ready-to-sale-parts   Ready to Sale Parts   — sellable "Added As New" parts
  /parts-sale-request    Parts Sale Request    — approve/reject sale requests
  /part-sales/new        New Parts Sale        — mirrors the device New Sale page
  /part-sales            Spare Part Sales      — sold spare parts
  /parts-dashboard       Parts Dashboard       — KPI cards + weekly bar charts

Sell is gated on an APPROVED, not-yet-consumed PartSaleRequest, so one
approval authorises exactly one sale.
"""
from utils.price_export import strip_price_columns as _strip_prices   # Pricing Export (2026-11-03)
import csv
import io
from collections import defaultdict
from datetime import timedelta, datetime
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Form, Request, HTTPException, Query
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse, StreamingResponse, Response
from sqlalchemy import select, func, text
from sqlalchemy.exc import ProgrammingError, DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from html import escape as esc

from templates_config import templates
from database import get_db
from utils.timezone import app_now, app_today
from models.user import User, UserRole
from models.spare_parts import SparePart
from models.part_request import PartRequest, PartSourcingRequest
from models.part_sales import PartSaleRequest, PartSale
from services.audit_engine import audit
from auth.dependencies import require_roles, verify_csrf

router = APIRouter(tags=["part_sales"], dependencies=[Depends(verify_csrf)])

allowed = require_roles(UserRole.admin, UserRole.sales, UserRole.sales_manager,
                        UserRole.spare_parts_manager)


def _as_uuid(v):
    import uuid as _u
    try:
        return _u.UUID(str(v))
    except (ValueError, AttributeError, TypeError):
        raise HTTPException(404, "Invalid id")


async def _consumed_map(db: AsyncSession) -> dict:
    """qty handed over per part — the same 'consumed' figure Part Master shows:
    every handover regardless of status (a row still shows its handover qty
    after moving on to "received"), pooled by name+make+model rather than
    part_id (a name spans several Part Master rows added across separate
    harvest/bulk uploads, and a request is only ever tied to whichever one
    was picked at handover time) and rather than by name ALONE (that pooled
    a Make/Model's handovers into an unrelated Make/Model's part just because
    both happen to share a name like "RAM") — see routers/spare_parts.py's
    parts_list for the full reasoning, including why the join to SparePart
    is an outer join. Keyed by part_id for the caller's convenience, same as
    spare_parts.py's own consumed_by_part."""
    # Row stock mode (Parts Data Fix applied): handovers already came off the
    # crate row, so nothing is netted here any more.
    from services.parts_stock import row_mode
    if await row_mode(db):
        return {}
    rows = (await db.execute(
        select(PartRequest.part_name, SparePart.make, SparePart.model,
               func.coalesce(func.sum(PartRequest.qty_handed_over), 0))
        .outerjoin(SparePart, PartRequest.part_id == SparePart.id)
        .group_by(PartRequest.part_name, SparePart.make, SparePart.model)
    )).all()
    by_group: dict = {}
    for name, make, model, q in rows:
        key = ((name or "").strip().lower(), (make or "").strip().lower(), (model or "").strip().lower())
        by_group[key] = by_group.get(key, 0) + int(q or 0)
    parts = (await db.execute(select(SparePart.id, SparePart.name, SparePart.make, SparePart.model))).all()
    return {
        str(pid): by_group.get(
            ((name or "").strip().lower(), (make or "").strip().lower(), (model or "").strip().lower()), 0)
        for pid, name, make, model in parts
    }


def _stock_of(part, consumed_map) -> int:
    return int(part.qty_in_stock or 0) - consumed_map.get(str(part.id), 0) - int(part.sold_qty or 0)


# ── Ready to Sale Parts ───────────────────────────────────────────────────────
async def _ready_parts_rows(db: AsyncSession):
    """Shared by the page (filter dropdowns) and the /data feed (everything else).
    Small dataset (parts "Added As New"), but built once so both endpoints
    agree on stock/status logic — no drift between the two."""
    parts = (await db.execute(
        select(SparePart)
        .where(SparePart.source == "new", SparePart.is_trashed.is_(False))
        .order_by(SparePart.name)
    )).scalars().all()
    consumed = await _consumed_map(db)

    # Latest request per part decides the Action column state.
    reqs = (await db.execute(
        select(PartSaleRequest).order_by(PartSaleRequest.created_at.desc())
    )).scalars().all()
    latest, approved_open = {}, {}
    for r in reqs:
        latest.setdefault(str(r.part_id), r)
        if r.status == "approved" and not r.is_consumed:
            approved_open.setdefault(str(r.part_id), r)

    rows = []
    for p in parts:
        stock = _stock_of(p, consumed)
        lr = latest.get(str(p.id))
        rows.append({
            "part": p, "stock": stock,
            "status": lr.status if lr else "",
            "can_sell": bool(approved_open.get(str(p.id))) and stock > 0,
            "pending": bool(lr and lr.status == "pending"),
            # Quantity from the latest request, so the page shows what was
            # actually asked for rather than only that a request exists.
            "requested_qty": (lr.qty_requested if lr else None),
        })
    # Ready to Sale Parts only lists parts actually available to sell — a row
    # whose real stock (In Stock − Sold − Consumed) is 0 or negative has
    # nothing left to raise a request or sell against, so it drops off the
    # table entirely rather than sitting there disabled.
    return [r for r in rows if r["stock"] > 0]


@router.get("/ready-to-sale-parts", response_class=HTMLResponse)
async def ready_to_sale_parts(request: Request, db: AsyncSession = Depends(get_db),
                              current_user: User = Depends(allowed)):
    rows = await _ready_parts_rows(db)
    makes = sorted({row["part"].make for row in rows if row["part"].make})
    models = sorted({row["part"].model for row in rows if row["part"].model})
    return templates.TemplateResponse("parts/ready_to_sale.html", {
        "request": request, "current_user": current_user,
        "makes": makes, "models": models,
    })


@router.get("/ready-to-sale-parts/data")
async def ready_to_sale_parts_data(request: Request,
                                   draw: int = Query(1), start: int = Query(0), length: int = Query(25),
                                   code: str = Query(""), name: str = Query(""),
                                   make: str = Query(""), model: str = Query(""),
                                   db: AsyncSession = Depends(get_db),
                                   current_user: User = Depends(allowed)):
    """DataTables server-side feed for Ready to Sale Parts."""
    rows = await _ready_parts_rows(db)
    # The table's own search box (DataTables search[value]) — was ignored, so
    # typing in it never filtered anything (2026-10-19). Matches Code, Name,
    # Make or Model, on top of the filter-bar fields above.
    q = (request.query_params.get("search[value]") or "").strip().lower()

    def matches(row):
        p = row["part"]
        if q and not any(q in (v or "").lower() for v in (p.part_code, p.name, p.make, p.model)):
            return False
        if code and code.lower() not in (p.part_code or "").lower():
            return False
        if name and name.lower() not in (p.name or "").lower():
            return False
        if make and (p.make or "") != make:
            return False
        if model and (p.model or "") != model:
            return False
        return True

    filtered = [r for r in rows if matches(r)]
    total = len(rows)
    page = filtered[start:start + length]

    def stock_badge(row):
        p = row["part"]
        if row["stock"] <= 0:
            return f'<span class="badge bg-danger">0</span>'
        if row["stock"] <= (p.min_stock_alert or 0):
            return f'<span class="badge bg-warning text-dark">{row["stock"]}</span>'
        return f'<span class="badge bg-success">{row["stock"]}</span>'

    def action_cell(row):
        # Sell straight away (2026-12-15, Pankaj): no sale request / approval
        # step any more — Sell is open whenever the part is in stock.
        p = row["part"]
        out = row["stock"] <= 0
        dis = ' disabled" tabindex="-1" aria-disabled="true' if out else ""
        return (
            f'<div class="text-nowrap">'
            f'<a href="/part-sales/new?part_id={p.id}" class="btn btn-sm btn-success py-0 px-2{dis}" '
            f'title="{"Out of stock" if out else "Sell this part"}">'
            f'<i class="bi bi-cart-check me-1"></i>Sell</a></div>'
        )

    data = []
    for row in page:
        p = row["part"]
        data.append([
            f'<span class="font-monospace fw-bold">{esc(p.part_code or "")}</span>',
            esc(p.name or ""),
            esc(p.make or "—"),
            esc(p.model or "—"),
            stock_badge(row),
            action_cell(row),
        ])

    return JSONResponse({
        "draw": draw, "recordsTotal": total, "recordsFiltered": len(filtered), "data": data,
    })


def _sellable_new(part) -> bool:
    """Only New parts (not Harvest, not in Trash) can be sold — the Ready to
    Sale Parts list shows only these, and the server now checks it too when a
    Sale Request or a New Parts Sale is saved (2026-11-09, Pankaj)."""
    return (part.source or "new") == "new" and not getattr(part, "is_trashed", False)


@router.post("/ready-to-sale-parts/{part_id}/request")
async def raise_sale_request(part_id: str, request: Request,
                             qty: str = Form("1"),
                             db: AsyncSession = Depends(get_db),
                             current_user: User = Depends(allowed)):
    part = (await db.execute(
        select(SparePart).where(SparePart.id == _as_uuid(part_id))
    )).scalar_one_or_none()
    if not part:
        raise HTTPException(404, "Part not found")
    if not _sellable_new(part):   # same rule as the Ready to Sale Parts list (2026-11-09)
        return RedirectResponse(url="/ready-to-sale-parts?error=Only+New+parts+can+be+sold", status_code=302)
    dup = (await db.execute(
        select(PartSaleRequest.id).where(PartSaleRequest.part_id == part.id,
                                         PartSaleRequest.status == "pending")
    )).scalar_one_or_none()
    if dup:
        return RedirectResponse(url="/ready-to-sale-parts?error=A+request+is+already+pending+for+this+part",
                                status_code=302)
    try:
        q = max(1, int(qty))
    except (ValueError, TypeError):
        q = 1
    req = PartSaleRequest(part_id=part.id, part_code=part.part_code, part_name=part.name,
                          make=part.make, model=part.model, qty_requested=q,
                          status="pending", requested_by=current_user.username)
    db.add(req)
    await audit(db, user=current_user, action="PART_SALE_REQUESTED",
                table_name="part_sale_requests", record_id=str(part.id),
                new_value={"part": part.part_code, "qty": q}, request=request)
    await db.commit()
    return RedirectResponse(url="/ready-to-sale-parts?success=Sale+request+raised", status_code=302)


# ── Parts Sale Request ────────────────────────────────────────────────────────
@router.get("/parts-sale-request", response_class=HTMLResponse)
async def parts_sale_requests(request: Request, db: AsyncSession = Depends(get_db),
                              current_user: User = Depends(allowed)):
    reqs = (await db.execute(
        select(PartSaleRequest).order_by(PartSaleRequest.created_at.desc())
    )).scalars().all()
    consumed = await _consumed_map(db)
    parts = {str(p.id): p for p in (await db.execute(select(SparePart))).scalars().all()}
    rows = [{"r": r, "stock": _stock_of(parts[str(r.part_id)], consumed)
             if str(r.part_id) in parts else 0} for r in reqs]
    return templates.TemplateResponse("parts/sale_requests.html", {
        "request": request, "current_user": current_user, "rows": rows,
    })


@router.post("/parts-sale-request/{req_id}/approve")
async def approve_sale_request(req_id: str, request: Request,
                               db: AsyncSession = Depends(get_db),
                               current_user: User = Depends(allowed)):
    r = (await db.execute(
        select(PartSaleRequest).where(PartSaleRequest.id == _as_uuid(req_id))
    )).scalar_one_or_none()
    if not r:
        raise HTTPException(404, "Request not found")
    r.status = "approved"
    r.actioned_at = app_now()
    r.actioned_by = current_user.username
    await audit(db, user=current_user, action="PART_SALE_REQUEST_APPROVED",
                table_name="part_sale_requests", record_id=str(r.id),
                new_value={"part": r.part_code}, request=request)
    await db.commit()
    return RedirectResponse(url="/parts-sale-request?success=Request+approved", status_code=302)


@router.post("/parts-sale-request/{req_id}/reject")
async def reject_sale_request(req_id: str, request: Request, reason: str = Form(""),
                              db: AsyncSession = Depends(get_db),
                              current_user: User = Depends(allowed)):
    r = (await db.execute(
        select(PartSaleRequest).where(PartSaleRequest.id == _as_uuid(req_id))
    )).scalar_one_or_none()
    if not r:
        raise HTTPException(404, "Request not found")
    r.status = "rejected"
    r.actioned_at = app_now()
    r.actioned_by = current_user.username
    r.reject_reason = (reason or "").strip()[:300] or None
    await audit(db, user=current_user, action="PART_SALE_REQUEST_REJECTED",
                table_name="part_sale_requests", record_id=str(r.id),
                new_value={"part": r.part_code}, request=request)
    await db.commit()
    return RedirectResponse(url="/parts-sale-request?success=Request+rejected", status_code=302)


async def _sale_form_ctx(db, user):
    """The New Sale form's shared pieces for the part sale form (2026-12-15):
    Sales Person users, Internal Only buyers, Billing From, Dispatch From."""
    from routers.sales import _billing_companies
    from utils.sales_person import sales_person_user_options, internal_buyer_options, sales_person_options
    from services.dispatch import active_locations
    bc, bd = await _billing_companies(db, user)
    return {"sales_person_users": await sales_person_user_options(db),
            "internal_buyers": await internal_buyer_options(db),
            "sales_person_options": await sales_person_options(db),
            "billing_companies": bc, "billing_default": bd,
            "dispatch_locations": await active_locations(db)}


async def _invoice_fields(db, user, billing_company_id, sales_person_username, sales_person,
                          ship_to_different, ship_address, ship_city, ship_state, dispatch_location_id):
    """Billing From snapshot, linked Sales Person / Internal Only, Ship To and
    Dispatch From for a part sale — worked out the same way as a device sale."""
    from models.company import Company
    from utils.sales_person import resolve_sales_person
    from services.dispatch import dispatch_snapshot
    from services.ship_to import ship_fields
    from routers.sales import _billing_companies
    out = {}
    comp = None
    if (billing_company_id or "").strip():
        comp = (await db.execute(select(Company).where(Company.id == _as_uuid(billing_company_id)))).scalar_one_or_none()
    if comp is None:
        _bc, bd = await _billing_companies(db, user)
        if bd:
            comp = (await db.execute(select(Company).where(Company.id == _as_uuid(bd)))).scalar_one_or_none()
    out.update({"company_id": comp.id if comp else None, "company_name": comp.company_name if comp else None,
                "company_address": comp.company_address if comp else None,
                "company_gstin": comp.company_gstin if comp else None,
                "company_state": comp.company_state if comp else None,
                "company_state_code": comp.company_state_code if comp else None,
                "company_phone": comp.company_phone if comp else None,
                "company_email": comp.company_email if comp else None})
    name, uname = await resolve_sales_person(db, sales_person_username, sales_person)
    out.update({"sales_person": name or None, "sales_person_username": uname or None,
                "internal_only": (name or "").strip() == "Internal Only"})
    out.update(ship_fields(ship_to_different, ship_address, ship_city, ship_state))
    out.update(await dispatch_snapshot(db, dispatch_location_id))
    return out


# ── New Parts Sale ────────────────────────────────────────────────────────────
async def _next_part_sale_number(db: AsyncSession) -> str:
    """Next PS-#### number, creating the sequence if the environment lacks it.

    This is called by the Sell page's GET handler purely to preview the number,
    so a missing sequence used to turn "click Sell" into a 500 — which is exactly
    what happened on the Supabase environment, where migrate_part_sales.py had
    never been run. The table can exist without the sequence because they are
    created by a one-off migration rather than by the schema auto-provisioner,
    so any environment that missed that migration hits it.

    Seeded past the highest existing sale number so recreating it on a database
    that already holds part sales cannot re-issue a number that is in use.
    """
    try:
        seq = (await db.execute(text("SELECT nextval('part_sale_number_seq')"))).scalar()
    except (ProgrammingError, DBAPIError):
        await db.rollback()          # the failed statement poisons the transaction
        highest = (await db.execute(
            text("SELECT COALESCE(MAX(NULLIF(regexp_replace(sale_number, '\\D', '', 'g'), '')::bigint), 0) "
                 "FROM part_sales")
        )).scalar() or 0
        await db.execute(text(
            "CREATE SEQUENCE IF NOT EXISTS part_sale_number_seq START WITH %d" % (int(highest) + 1)))
        await db.commit()
        seq = (await db.execute(text("SELECT nextval('part_sale_number_seq')"))).scalar()
    return f"PS-{seq:04d}"


@router.get("/part-sales/new", response_class=HTMLResponse)
async def part_sale_new_form(request: Request, db: AsyncSession = Depends(get_db),
                             current_user: User = Depends(allowed),
                             part_id: str = Query(default="")):
    from utils.price_export import price_add_block   # a sale sets its price (2026-11-03)
    _blk = price_add_block(current_user, "part_sales", "/part-sales")
    if _blk is not None:
        return _blk
    parts = (await db.execute(
        select(SparePart)
        .where(SparePart.source == "new", SparePart.is_trashed.is_(False))
        .order_by(SparePart.name)
    )).scalars().all()
    consumed = await _consumed_map(db)
    # Any New part in stock can be sold (2026-12-15: no approval step).
    options = [{
        "id": str(p.id), "name": p.name, "make": p.make or "", "model": p.model or "",
        "available": _stock_of(p, consumed), "unit_price": float(p.unit_price or 0),
    } for p in parts if _stock_of(p, consumed) > 0]
    from utils.price_export import blank_prices as _bp   # Pricing View (2026-11-03)
    _bp(current_user, "part_sales", options, ["unit_price"])
    return templates.TemplateResponse("parts/sale_new.html", {
        "request": request, "current_user": current_user,
        **(await _sale_form_ctx(db, current_user)),
        "options": options, "prefill_part_id": part_id,
        "next_sale_number": await _next_part_sale_number(db),
        "today": app_today().isoformat(),
    })


@router.post("/part-sales/new")
async def create_part_sale(request: Request,
                           part_id: str = Form(...),
                           qty: str = Form("1"),
                           sale_price: str = Form(...),
                           customer_name: str = Form(""),
                           sales_person: str = Form(""),
                           customer_phone: str = Form(""),
                           customer_state: str = Form(default=None),
                           customer_address: str = Form(""),
                           invoice_no: str = Form(""),
                           payment_mode: str = Form("cash"),
                           notes: str = Form(""),
                           sale_date: str = Form(""),
                           sales_person_username: str = Form(""),
                           billing_company_id: str = Form(""),
                           dispatch_location_id: str = Form(""),
                           ship_to_different: str = Form(""),
                           ship_address: str = Form(""),
                           ship_city: str = Form(""),
                           ship_state: str = Form(""),
                           db: AsyncSession = Depends(get_db),
                           current_user: User = Depends(allowed)):
    part = (await db.execute(
        select(SparePart).where(SparePart.id == _as_uuid(part_id))
    )).scalar_one_or_none()
    if not part:
        raise HTTPException(404, "Part not found")
    if not _sellable_new(part):   # same rule as the Ready to Sale Parts list (2026-11-09)
        return RedirectResponse(url="/part-sales/new?error=Only+New+parts+can+be+sold", status_code=302)

    consumed = await _consumed_map(db)
    available = _stock_of(part, consumed)
    try:
        q = int(qty)
    except (ValueError, TypeError):
        q = 1
    if q < 1:
        q = 1
    # Server-side guard — the form also enforces this, but never trust the client.
    if q > available:
        return RedirectResponse(
            url=f"/part-sales/new?error=Sale+Quantity+({q})+exceeds+Available+Quantity+({available})",
            status_code=302)

    approval = (await db.execute(
        select(PartSaleRequest)
        .where(PartSaleRequest.part_id == part.id, PartSaleRequest.status == "approved",
               PartSaleRequest.is_consumed.is_(False))
        .order_by(PartSaleRequest.created_at)
    )).scalars().first()
    # An old approved request is used up if there is one; none is needed (2026-12-15).

    try:
        unit = Decimal(str(sale_price or "0"))
    except (InvalidOperation, ValueError):
        return RedirectResponse(url="/part-sales/new?error=Invalid+sale+price", status_code=302)

    stock_unit = Decimal(str(part.unit_price or 0))
    total = unit * q

    # Sale Date defaults to now; a selected date keeps the current time-of-day
    # so ordering within a day still makes sense for a backdated entry.
    now_dt = app_now()
    resolved_sold_at = now_dt
    if sale_date:
        try:
            resolved_sold_at = datetime.combine(
                datetime.strptime(sale_date, "%Y-%m-%d").date(), now_dt.time())
        except ValueError:
            pass

    sale = PartSale(
        sale_number=await _next_part_sale_number(db),
        part_id=part.id, request_id=(approval.id if approval else None),
        part_code=part.part_code, part_name=part.name, make=part.make, model=part.model,
        qty=q, stock_unit_price=stock_unit, sale_unit_price=unit,
        total_sale_price=total, margin=(unit - stock_unit) * q,
        customer_name=customer_name or None, customer_phone=customer_phone or None,
        customer_state=customer_state or None, customer_address=customer_address or None,
        invoice_no=invoice_no or None,
        payment_mode=payment_mode or None, notes=notes or None,
        sold_by=current_user.username,
        sold_at=resolved_sold_at,
        **(await _invoice_fields(db, current_user, billing_company_id, sales_person_username, sales_person,
                                 ship_to_different, ship_address, ship_city, ship_state, dispatch_location_id)),
    )
    db.add(sale)
    part.sold_qty = int(part.sold_qty or 0) + q      # feeds Part Master's Sold column
    if approval:
        approval.is_consumed = True                   # an old approval is used up
    await audit(db, user=current_user, action="PART_SALE_CREATED",
                table_name="part_sales", record_id=str(part.id),
                new_value={"sale_number": sale.sale_number, "qty": q,
                           "unit": str(unit), "total": str(total)}, request=request)
    try:
        await db.commit()
    except Exception as exc:
        await db.rollback()
        from urllib.parse import quote
        return RedirectResponse(
            url=f"/part-sales/new?error={quote('Could not save sale: ' + str(exc)[:150])}",
            status_code=302)
    return RedirectResponse(url=f"/part-sales?success=Sale+{sale.sale_number}+recorded",
                            status_code=302)


# ── Spare Part Sales ──────────────────────────────────────────────────────────
def _parse_simple_date(s: str):
    if not s:
        return None
    try:
        return datetime.strptime(s.strip(), "%Y-%m-%d")
    except ValueError:
        return None


def _part_sales_filters(date_from, date_to):
    """Filter clauses shared by the /part-sales page and its CSV export, so
    export can never drift from what the table is showing."""
    w = []
    d_from = _parse_simple_date(date_from)
    if d_from:
        w.append(PartSale.sold_at >= d_from)
    d_to = _parse_simple_date(date_to)
    if d_to:
        w.append(PartSale.sold_at <= d_to.replace(hour=23, minute=59, second=59))
    return w


@router.get("/part-sales", response_class=HTMLResponse)
async def part_sales_list(request: Request,
                          date_from: str = Query(default=""),
                          date_to: str = Query(default=""),
                          db: AsyncSession = Depends(get_db),
                          current_user: User = Depends(allowed)):
    sales = (await db.execute(
        select(PartSale).where(*_part_sales_filters(date_from, date_to))
        .order_by(PartSale.sold_at.desc())
    )).scalars().all()
    # Option C dashboard (2026-11-14, Pankaj) — services/part_sales_dash.py.
    dash_kpis, dash_widgets = [], []
    try:
        from services.part_sales_dash import build as _ps_dash
        from templates_config import _can
        dash_kpis, dash_widgets = await _ps_dash(db, _parse_simple_date(date_from), _parse_simple_date(date_to),
                                                 _can(current_user, "part_sales", "pricing"))
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Part Sales dashboard failed")
        from utils.db_safe import rollback_keep_user
        await rollback_keep_user(db, current_user)
    return templates.TemplateResponse("parts/sales_list.html", {
        "request": request, "current_user": current_user, "sales": sales,
        "dash_kpis": dash_kpis, "dash_widgets": dash_widgets,
        "date_from": date_from, "date_to": date_to,
        "sales_person_users": await __import__("utils.sales_person", fromlist=["x"]).sales_person_user_options(db),
    })


@router.get("/part-sales/export")
async def export_part_sales_filtered(
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
):
    """CSV export of exactly what the /part-sales table is currently
    showing — same _part_sales_filters() the page uses, so this can never
    drift from the filtered view."""
    sales = (await db.execute(   # no row cap (2026-12-01)
        select(PartSale).where(*_part_sales_filters(date_from, date_to))
        .order_by(PartSale.sold_at.desc())
    )).scalars().all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Sale ID", "Date", "Part Name", "Part Make", "Part Model", "Qty",
                     "Stock Unit Price", "Sale Unit Price", "Margin", "Payment Mode", "Sales Person"])
    for s in sales:
        writer.writerow([
            s.sale_number, s.sold_at.strftime("%d-%b-%Y %H:%M") if s.sold_at else "",
            s.part_name or "", s.make or "", s.model or "", s.qty,
            float(s.stock_unit_price) if s.stock_unit_price is not None else "",
            float(s.sale_unit_price or 0),
            float(s.margin) if s.margin is not None else "",
            s.payment_mode or "", s.sold_by or "",
        ])
    output.seek(0)
    return await _strip_prices(Response(
        content=output.getvalue().encode(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=part_sales_filtered.csv"},
    ), current_user, "part_sales", ["Stock Unit Price", "Sale Unit Price", "Margin"])


# ── Part sale detail + bulk actions (2026-12-15, Pankaj) ─────────────────────
def _ps_ids(ids):
    import uuid as _u
    out = []
    for v in ids or []:
        for x in str(v).split(","):
            try:
                out.append(_u.UUID(x.strip()))
            except ValueError:
                pass
    return out


def _ps_csv(sales):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Sale ID", "Invoice", "Date", "Part Code", "Part Name", "Part Make", "Part Model", "Qty",
                     "Stock Unit Price", "Sale Unit Price", "Total", "Margin", "Customer", "Phone",
                     "Payment Mode", "Sales Person", "Sold By", "Notes"])
    for s in sales:
        writer.writerow([
            s.sale_number, s.invoice_no or "", s.sold_at.strftime("%d-%b-%Y %H:%M") if s.sold_at else "",
            s.part_code or "", s.part_name or "", s.make or "", s.model or "", s.qty,
            float(s.stock_unit_price) if s.stock_unit_price is not None else "",
            float(s.sale_unit_price or 0), float(s.total_sale_price or 0),
            float(s.margin) if s.margin is not None else "",
            s.customer_name or "", s.customer_phone or "", s.payment_mode or "",
            s.sales_person or "", s.sold_by or "", s.notes or "",
        ])
    return output.getvalue().encode()


@router.post("/part-sales/export-selected")
async def part_sales_export_selected(ids: list[str] = Form(default=[]), db: AsyncSession = Depends(get_db),
                                     current_user: User = Depends(allowed)):
    uids = _ps_ids(ids)
    sales = (await db.execute(select(PartSale).where(PartSale.id.in_(uids))
                              .order_by(PartSale.sold_at.desc()))).scalars().all() if uids else []
    return await _strip_prices(Response(content=_ps_csv(sales), media_type="text/csv",
                                        headers={"Content-Disposition": "attachment; filename=part_sales_selected.csv"}),
                               current_user, "part_sales", ["Stock Unit Price", "Sale Unit Price", "Total", "Margin"])


@router.post("/part-sales/bulk-delete")
async def part_sales_bulk_delete(request: Request, ids: list[str] = Form(default=[]), confirm: str = Form(""),
                                 db: AsyncSession = Depends(get_db), current_user: User = Depends(allowed)):
    """Permanent delete of the ticked part sales. Each sale's qty goes back to
    its part's stock (Part Master Sold column goes down), audit-logged first."""
    from urllib.parse import quote
    if (confirm or "").strip().upper() != "DELETE":
        return RedirectResponse(url="/part-sales?error=" + quote("Type DELETE to confirm"), status_code=302)
    uids = _ps_ids(ids)
    sales = (await db.execute(select(PartSale).where(PartSale.id.in_(uids)))).scalars().all() if uids else []
    if not sales:
        return RedirectResponse(url="/part-sales?error=" + quote("Select at least one sale"), status_code=302)
    for s in sales:
        part = (await db.execute(select(SparePart).where(SparePart.id == s.part_id))).scalar_one_or_none() if s.part_id else None
        if part:
            part.sold_qty = max(0, int(part.sold_qty or 0) - int(s.qty or 0))
        await audit(db, user=current_user, action="PART_SALE_DELETED", table_name="part_sales",
                    record_id=str(s.id),
                    new_value={"sale": s.sale_number, "invoice": s.invoice_no, "part": s.part_code,
                               "name": s.part_name, "qty": s.qty, "unit": str(s.sale_unit_price),
                               "total": str(s.total_sale_price), "customer": s.customer_name,
                               "stock_returned": bool(part)},
                    request=request)
        await db.delete(s)
    await db.commit()
    return RedirectResponse(url="/part-sales?success=" + quote(f"{len(sales)} part sale(s) deleted; their qty is back in stock"),
                            status_code=302)


@router.post("/part-sales/link-sales-person")
async def part_sales_link_person(request: Request, ids: list[str] = Form(default=[]),
                                 sales_person_username: str = Form(""),
                                 db: AsyncSession = Depends(get_db), current_user: User = Depends(allowed)):
    from urllib.parse import quote
    from utils.sales_person import resolve_sales_person
    name, uname = await resolve_sales_person(db, sales_person_username, "")
    if not name:
        return RedirectResponse(url="/part-sales?error=" + quote("Pick a sales person"), status_code=302)
    uids = _ps_ids(ids)
    sales = (await db.execute(select(PartSale).where(PartSale.id.in_(uids)))).scalars().all() if uids else []
    before = {s.sale_number: s.sales_person for s in sales}
    for s in sales:
        s.sales_person = name
    await audit(db, user=current_user, action="PART_SALES_PERSON_LINKED", table_name="part_sales",
                record_id=f"bulk:{len(sales)}", new_value={"sales_person": name, "username": uname, "before": before},
                request=request)
    await db.commit()
    return RedirectResponse(url="/part-sales?success=" + quote(f"{len(sales)} part sale(s) linked to {name}"),
                            status_code=302)


@router.get("/part-sales/{sale_id}", response_class=HTMLResponse)
async def part_sale_detail(request: Request, sale_id: str, db: AsyncSession = Depends(get_db),
                           current_user: User = Depends(allowed)):
    s = (await db.execute(select(PartSale).where(PartSale.id == _as_uuid(sale_id)))).scalar_one_or_none()
    if not s:
        return RedirectResponse(url="/part-sales?error=Sale+not+found", status_code=302)
    part = (await db.execute(select(SparePart).where(SparePart.id == s.part_id))).scalar_one_or_none() if s.part_id else None
    req = (await db.execute(select(PartSaleRequest).where(PartSaleRequest.id == s.request_id))).scalar_one_or_none() if s.request_id else None
    return templates.TemplateResponse("parts/sale_detail.html", {
        "request": request, "current_user": current_user, "s": s, "part": part, "req": req,
    })


# ── Parts Dashboard ───────────────────────────────────────────────────────────
def _week_buckets(n_weeks: int = 8):
    """(labels, [start,end) bounds) for the last n weeks, oldest first."""
    today = app_now().date()
    monday = today - timedelta(days=today.weekday())
    out = []
    for i in range(n_weeks - 1, -1, -1):
        start = monday - timedelta(weeks=i)
        out.append((start.strftime("%d %b"), start, start + timedelta(days=7)))
    return [x[0] for x in out], [(x[1], x[2]) for x in out]


def _bucket_counts(dates, bounds):
    counts = [0] * len(bounds)
    for d in dates:
        if not d:
            continue
        dd = d.date() if hasattr(d, "date") else d
        for i, (s, e) in enumerate(bounds):
            if s <= dd < e:
                counts[i] += 1
                break
    return counts


def _range_week_buckets(d_from, d_to, max_weeks: int = 26):
    """Weekly buckets covering d_from..d_to (Monday-aligned, at most the last
    max_weeks weeks of the range), same shape as _week_buckets."""
    end = d_to or app_now().date()
    start = d_from or (end - timedelta(weeks=7))
    if start > end:
        start, end = end, start
    m0 = start - timedelta(days=start.weekday())
    m1 = end - timedelta(days=end.weekday())
    n = min(max_weeks, (m1 - m0).days // 7 + 1)
    first = m1 - timedelta(weeks=n - 1)
    out = [(first + timedelta(weeks=i)) for i in range(n)]
    return [d.strftime("%d %b") for d in out], [(d, d + timedelta(days=7)) for d in out]


@router.get("/parts-dashboard", response_class=HTMLResponse)
async def parts_dashboard(request: Request, db: AsyncSession = Depends(get_db),
                          current_user: User = Depends(allowed),
                          category: str = "", make: str = "", source: str = "",
                          date_from: str = "", date_to: str = ""):
    """Filters (2026-12-02, Pankaj): Categories, Makes (multi-select), Added As
    (New / Harvest) narrow the parts every tile and chart counts; Date From /
    To set the weeks of the weekly charts (default: the last 8 weeks)."""
    # Dashboard View (2026-11-14): this page is only a dashboard — no tick, no page.
    from services.dash_access import dashboard_allowed
    if not dashboard_allowed(current_user, "/parts-dashboard"):
        raise HTTPException(status_code=403, detail="Access denied — Dashboard View is not enabled for your role")
    from datetime import datetime as _dt
    def _many(v):
        return [x.strip() for x in (v or "").split(",") if x.strip()]
    def _day(v):
        try:
            return _dt.strptime((v or "").strip(), "%Y-%m-%d").date()
        except ValueError:
            return None
    f_cats, f_makes = _many(category), _many(make)
    d_from, d_to = _day(date_from), _day(date_to)
    all_parts = (await db.execute(
        select(SparePart).where(SparePart.is_trashed.is_(False))
    )).scalars().all()
    cat_opts = sorted({(p.category or "").strip() for p in all_parts if (p.category or "").strip()}, key=str.lower)
    make_opts = sorted({(p.make or "").strip() for p in all_parts if (p.make or "").strip()}, key=str.lower)
    parts = [p for p in all_parts
             if (not f_cats or (p.category or "").strip() in f_cats)
             and (not f_makes or (p.make or "").strip().lower() in {m.lower() for m in f_makes})
             and (source not in ("new", "harvest") or ((p.source == "harvest") == (source == "harvest")))]
    part_filtered = bool(f_cats or f_makes or source in ("new", "harvest"))
    part_ids = {p.id for p in parts}
    consumed = await _consumed_map(db)

    total_qty = sum(max(_stock_of(p, consumed), 0) for p in parts)
    part_types = len(parts)
    below_min = sum(1 for p in parts
                    if 0 < _stock_of(p, consumed) <= int(p.min_stock_alert or 0))
    out_of_stock = sum(1 for p in parts if _stock_of(p, consumed) <= 0)
    total_new = sum(1 for p in parts if (p.source or "new") != "harvest")
    total_harvest = sum(1 for p in parts if p.source == "harvest")
    stock_value = sum(max(_stock_of(p, consumed), 0) * float(p.unit_price or 0) for p in parts)

    labels, bounds = _range_week_buckets(d_from, d_to) if (d_from or d_to) else _week_buckets()
    all_reqs = (await db.execute(select(PartRequest))).scalars().all()
    if part_filtered:   # requests for the filtered parts (or, unlinked, for a filtered category)
        all_reqs = [r for r in all_reqs if r.part_id in part_ids
                    or (r.part_id is None and f_cats and (r.part_category or "").strip() in f_cats)]
    part_req_dates = [r.created_at for r in all_reqs if r.request_type != "faulty"]
    faulty_dates = [r.created_at for r in all_reqs if r.request_type == "faulty"]
    sourcing_dates = [r.created_at for r in
                      (await db.execute(select(PartSourcingRequest))).scalars().all()
                      if not part_filtered or r.part_id in part_ids]
    sold_dates = [s.sold_at for s in (await db.execute(select(PartSale))).scalars().all()
                  if not part_filtered or s.part_id in part_ids]

    # Option C dashboard (2026-11-14, Pankaj): this page IS the dashboard (no View Data).
    from services import dash_widgets as dw
    try:
        stock = [(p, max(_stock_of(p, consumed), 0)) for p in parts]
        low = sorted([(p, q) for p, q in stock if 0 < q <= int(p.min_stock_alert or 0)],
                     key=lambda pq: pq[1] / max(1, int(pq[0].min_stock_alert or 1)))[:6]
        by_cat = {}
        for p, q in stock:
            k = (p.category or "Other").strip() or "Other"
            by_cat[k] = by_cat.get(k, 0) + q * float(p.unit_price or 0)
        if not any(by_cat.values()):            # no prices: by units
            by_cat = {}
            for p, q in stock:
                k = (p.category or "Other").strip() or "Other"
                by_cat[k] = by_cat.get(k, 0) + q
        cats = sorted(by_cat.items(), key=lambda kv: -kv[1])
        cols = ["teal", "blue", "indigo", "cyan", "violet"]
        dparts = [(k[:18], v, cols[i]) for i, (k, v) in enumerate(cats[:5]) if v] + (
            [("Other", sum(v for _, v in cats[5:]), "grey")] if sum(v for _, v in cats[5:]) else [])
        new_u = sum(q for p, q in stock if (p.source or "new") != "harvest")
        harv_u = sum(q for p, q in stock if p.source == "harvest")
        top = sorted(stock, key=lambda pq: -pq[1])[:7]
        open_req = sum(1 for r in all_reqs if (r.status or "").lower() in ("pending", "open", "requested", "approved"))
        healthy = part_types - below_min - out_of_stock
        health = healthy * 100 / part_types if part_types else 0
        from templates_config import _can
        _pv = _can(current_user, "parts_dashboard", "pricing")   # money follows Pricing View (2026-11-14)
        dash_kpis = [dw.kpi("Parts value", dw.inr(stock_value) if _pv else "—", "in stock", True, "teal", style="spark"),
                     dw.kpi("Part numbers", dw.num(part_types), "in Part Master", True, "blue", style="spark"),
                     dw.kpi("Units in stock", dw.num(total_qty), "new %s · harvest %s" % (dw.num(new_u), dw.num(harv_u)), True, "indigo", style="spark"),
                     dw.kpi("Below minimum", dw.num(below_min), "reorder", not below_min, "red", style="spark"),
                     dw.kpi("Out of stock", dw.num(out_of_stock), "part numbers", not out_of_stock, "amber", style="spark"),
                     dw.kpi("Open part requests", dw.num(open_req), "not handed over", not open_req, "violet", style="spark")]
        weekly = dw.area("Requests, sourcing and sales by week", 8, labels,
                         [("Part requests", _bucket_counts(part_req_dates, bounds), "teal"),
                          ("Sourcing requests", _bucket_counts(sourcing_dates, bounds), "blue"),
                          ("Faulty", _bucket_counts(faulty_dates, bounds), "red")], legv="sum", sub="Per week")
        gauge = dw.gauge("Stock health", 4, health, "%d%%" % round(health), "above minimum", "teal",
                         [("Below min", dw.num(below_min)), ("Out", dw.num(out_of_stock)), ("OK", dw.num(max(healthy, 0)))])
        low_w = (dw.hbars("Below minimum", 4, [((p.name or "—")[:20], q, "%d / %d" % (q, int(p.min_stock_alert or 0))) for p, q in low],
                          color="red", lw="120px", sub="On hand / minimum")
                 if low else dw.insight("Below minimum", 4, [("✓", "No parts below minimum.", "green")]))
        donut = (dw.donut("Stock by category", 4, dparts, dw.inr(stock_value) if stock_value and _pv else dw.num(total_qty), "in stock" if _pv else "units in stock",
                          kind="n") if dparts else dw.insight("Stock by category", 4, [("i", "No stock.", "slate")]))
        src = dw.donut("New vs harvest", 4, [p for p in [("New", new_u, "blue"), ("Harvest", harv_u, "green")] if p[1]] or [("None", 1, "grey")],
                       dw.num(new_u + harv_u), "units")
        top_w = (dw.hbars("Most stock", 6, [((p.name or "—")[:22], q) for p, q in top], color="teal", lw="140px", sub="Units on hand")
                 if top else dw.insight("Most stock", 6, [("i", "No stock.", "slate")]))
        _sold = _bucket_counts(sold_dates, bounds)
        sold_w = (dw.bars("Parts marked sold", 6, labels, [("Sold", _sold, "teal")], bmax="30px", sub="Per week")
                  if any(_sold) else dw.insight("Parts marked sold", 6, [("i", "No parts marked sold in these weeks.", "slate")]))
        dash_widgets = dw.layout([(360, [weekly, gauge]), (360, [low_w, donut, src]), (360, [top_w, sold_w])])
    except Exception:
        import logging
        logging.getLogger(__name__).exception("parts dashboard failed")
        dash_kpis, dash_widgets = [], []
    return templates.TemplateResponse("parts/dashboard.html", {
        "request": request, "current_user": current_user,
        "dash_kpis": dash_kpis, "dash_widgets": dash_widgets,
        "cat_opts": cat_opts, "make_opts": make_opts,
        "f_category": category, "f_make": make, "f_source": source, "f_from": date_from, "f_to": date_to,
        "cards": {
            "total_qty": total_qty, "part_types": part_types,
            "below_min": below_min, "out_of_stock": out_of_stock,
            "total_new": total_new, "total_harvest": total_harvest,
            "stock_value": stock_value,
        },
        "week_labels": labels,
        "series": {
            "part_requests": _bucket_counts(part_req_dates, bounds),
            "faulty_requests": _bucket_counts(faulty_dates, bounds),
            "sourcing_requests": _bucket_counts(sourcing_dates, bounds),
            "marked_sold": _bucket_counts(sold_dates, bounds),
        },
    })


# ── Part sale Invoice, Delivery Challan and Edit (2026-12-15, Pankaj) ────────
# Same documents and form as a device sale. The Tax Invoice has one line (the
# part, its qty and price) and no Annexure; the challan lists the part.
async def _part_sale_or_404(db, sale_id):
    s = (await db.execute(select(PartSale).where(PartSale.id == _as_uuid(sale_id)))).scalar_one_or_none()
    if not s:
        raise HTTPException(404, "Part sale not found")
    return s


@router.get("/part-sales/{sale_id}/invoice", response_class=HTMLResponse)
async def part_sale_invoice(request: Request, sale_id: str, db: AsyncSession = Depends(get_db),
                            current_user: User = Depends(allowed)):
    from utils.price_export import price_view_block as _pvb
    _blk = _pvb(current_user, "part_sales", "/part-sales")
    if _blk is not None:
        return _blk
    from routers.invoices import _sale_company, _compute_gst, _fetch_gst_rates, _brand
    from utils.tax_lines import split_tax
    s = await _part_sale_or_404(db, sale_id)
    company = await _sale_company(db, s)
    intra_pct, inter_pct = await _fetch_gst_rates(db)
    gross = float(s.total_sale_price or 0)
    gst = _compute_gst(gross, company["state"], s.customer_state or "Delhi",
                       intra_rate=intra_pct, inter_rate=inter_pct)
    q = int(s.qty or 1)
    line = {"brand": s.part_name or "Spare part", "model": "", "qty": q,
            "taxable": gst["taxable"], "gross": gross, "rate": round(gst["taxable"] / q, 2) if q else 0,
            "desc": " · ".join(x for x in [s.make, s.model, s.part_code] if x) or "Spare part",
            "hsn": "8473"}
    tx, totals = split_tax([line["taxable"]], gst, [gross])
    if tx:
        line["tax"] = tx[0]
    lines = {"items": [], "groups": [line], "adapter": None, "tax_totals": totals, "qty_total": q}
    invoice_no = s.invoice_no or s.sale_number
    return templates.TemplateResponse("invoices/print.html", {
        "request": request, "current_user": current_user,
        "sale": s, "device": None, "lot": None, "company": company, "invoice_no": invoice_no,
        "gst": gst, "lines": lines, "extra_notes": [s.notes.strip()] if (s.notes or "").strip() else [],
        "policy": await __import__("routers.terms_conditions", fromlist=["x"]).doc_policy(db, "tax_invoice"),
        "period": None,
        "brand": await _brand(db, company.get("id") or s.company_id),
        "back_href": "/part-sales", "back_label": "Back to Part Sales",
    })


@router.get("/part-sales/{sale_id}/challan", response_class=HTMLResponse)
async def part_sale_challan(request: Request, sale_id: str, db: AsyncSession = Depends(get_db),
                            current_user: User = Depends(allowed)):
    from routers.invoices import _sale_company, _brand
    s = await _part_sale_or_404(db, sale_id)
    company = await _sale_company(db, s)
    return templates.TemplateResponse("invoices/waybill.html", {
        "request": request, "current_user": current_user,
        "sale": s, "device": None, "lot": None, "items": [], "adapter_qty": 0, "part_sale": s,
        "company": company, "invoice_no": s.invoice_no or s.sale_number,
        "brand": await _brand(db, company.get("id") or s.company_id),
        "policy": await __import__("routers.terms_conditions", fromlist=["x"]).doc_policy(db, "sale_challan"),
    })


@router.get("/part-sales/{sale_id}/edit", response_class=HTMLResponse)
async def part_sale_edit_form(request: Request, sale_id: str, db: AsyncSession = Depends(get_db),
                              current_user: User = Depends(allowed)):
    from utils.price_export import price_add_block
    _blk = price_add_block(current_user, "part_sales", "/part-sales")
    if _blk is not None:
        return _blk
    s = await _part_sale_or_404(db, sale_id)
    part = (await db.execute(select(SparePart).where(SparePart.id == s.part_id))).scalar_one_or_none() if s.part_id else None
    consumed = await _consumed_map(db)
    avail = (_stock_of(part, consumed) if part else 0) + int(s.qty or 0)   # this sale's own qty is free to keep
    options = [{"id": str(part.id) if part else "", "name": s.part_name or "", "make": s.make or "", "model": s.model or "",
                "available": avail, "unit_price": float(s.sale_unit_price or 0)}]
    edit = {"id": str(s.id), "sale_number": s.sale_number, "invoice_no": s.invoice_no or "", "qty": s.qty,
            "unit": float(s.sale_unit_price or 0), "payment": s.payment_mode or "", "notes": s.notes or "",
            "sold_at": s.sold_at.strftime("%Y-%m-%d") if s.sold_at else "",
            "fields": {"customer_name": s.customer_name or "", "customer_phone": s.customer_phone or "",
                       "customer_state": s.customer_state or "", "customer_address": s.customer_address or "",
                       "sales_person_username": s.sales_person_username or "",
                       "billing_company_id": str(s.company_id) if s.company_id else "",
                       "dispatch_location_id": str(s.dispatch_location_id) if s.dispatch_location_id else "",
                       "ship_to_different": "1" if s.ship_to_different else "0",
                       "ship_address": s.ship_address or "", "ship_city": s.ship_city or "",
                       "ship_state": s.ship_state or ""}}
    if s.internal_only:
        edit["fields"]["sales_person"] = "Internal Only"
    return templates.TemplateResponse("parts/sale_new.html", {
        "request": request, "current_user": current_user, **(await _sale_form_ctx(db, current_user)),
        "options": options, "prefill_part_id": options[0]["id"], "edit": edit,
        "next_sale_number": s.sale_number, "today": app_today().isoformat(),
    })


@router.post("/part-sales/{sale_id}/edit")
async def part_sale_edit_save(request: Request, sale_id: str,
                              qty: str = Form("1"), sale_price: str = Form(...),
                              customer_name: str = Form(""), sales_person: str = Form(""),
                              customer_phone: str = Form(""), customer_state: str = Form(default=None),
                              customer_address: str = Form(""), invoice_no: str = Form(""),
                              payment_mode: str = Form(""), notes: str = Form(""), sale_date: str = Form(""),
                              sales_person_username: str = Form(""), billing_company_id: str = Form(""),
                              dispatch_location_id: str = Form(""), ship_to_different: str = Form(""),
                              ship_address: str = Form(""), ship_city: str = Form(""), ship_state: str = Form(""),
                              db: AsyncSession = Depends(get_db), current_user: User = Depends(allowed)):
    from urllib.parse import quote
    from utils.price_export import price_add_block
    _blk = price_add_block(current_user, "part_sales", "/part-sales")
    if _blk is not None:
        return _blk
    s = await _part_sale_or_404(db, sale_id)
    back = f"/part-sales/{sale_id}/edit"
    part = (await db.execute(select(SparePart).where(SparePart.id == s.part_id))).scalar_one_or_none() if s.part_id else None
    try:
        q = max(1, int(qty))
        unit = Decimal(str(sale_price or "0"))
    except (ValueError, TypeError, InvalidOperation):
        return RedirectResponse(url=back + "?error=" + quote("Check the quantity and price"), status_code=302)
    if unit < 0:
        return RedirectResponse(url=back + "?error=" + quote("Price cannot be negative"), status_code=302)
    consumed = await _consumed_map(db)
    avail = (_stock_of(part, consumed) if part else 0) + int(s.qty or 0)
    if q > avail:
        return RedirectResponse(url=back + "?error=" + quote(f"Quantity ({q}) exceeds Available Quantity ({avail})"), status_code=302)
    before = {"qty": s.qty, "unit": str(s.sale_unit_price), "customer": s.customer_name, "invoice": s.invoice_no,
              "sales_person": s.sales_person, "payment": s.payment_mode}
    if part:
        part.sold_qty = max(0, int(part.sold_qty or 0) - int(s.qty or 0) + q)
    stock_unit = Decimal(str(s.stock_unit_price or 0))
    s.qty, s.sale_unit_price = q, unit
    s.total_sale_price = (unit * q).quantize(Decimal("0.01"))
    s.margin = (unit - stock_unit) * q
    s.customer_name = customer_name.strip() or None
    s.customer_phone = customer_phone.strip() or None
    s.customer_state = (customer_state or "").strip() or None
    s.customer_address = customer_address.strip() or None
    s.invoice_no = invoice_no.strip() or None
    s.payment_mode = payment_mode or s.payment_mode
    s.notes = notes.strip() or None
    d = _parse_simple_date(sale_date)
    if d and s.sold_at and d.date() != s.sold_at.date():
        s.sold_at = d.replace(hour=s.sold_at.hour, minute=s.sold_at.minute)
    for k, v in (await _invoice_fields(db, current_user, billing_company_id, sales_person_username, sales_person,
                                       ship_to_different, ship_address, ship_city, ship_state,
                                       dispatch_location_id)).items():
        setattr(s, k, v)
    await audit(db, user=current_user, action="PART_SALE_EDITED", table_name="part_sales", record_id=str(s.id),
                new_value={"sale": s.sale_number, "before": before,
                           "after": {"qty": s.qty, "unit": str(s.sale_unit_price), "customer": s.customer_name,
                                     "invoice": s.invoice_no, "sales_person": s.sales_person, "payment": s.payment_mode}},
                request=request)
    await db.commit()
    return RedirectResponse(url="/part-sales?success=" + quote(f"Sale {s.sale_number} updated"), status_code=302)
