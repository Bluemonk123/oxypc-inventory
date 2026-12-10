"""Sales Orders (2026-11-01) — read-only list + detail. SOs are created by
services/sales_orders.py when a Buyer Deal's Quotation Level 2 is approved;
Accounts verifies them from the Accounts Dashboard."""
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from templates_config import templates
from database import get_db
from auth.dependencies import get_current_user, verify_csrf
from models.user import User
from models.crm import CRMSalesOrder, MATERIAL_TYPES

router = APIRouter(prefix="/crm/sales-orders", tags=["crm-sales-orders"], dependencies=[Depends(verify_csrf)])


@router.get("", response_class=HTMLResponse)
async def list_sales_orders(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    orders = (await db.execute(
        select(CRMSalesOrder)
        .options(selectinload(CRMSalesOrder.contact), selectinload(CRMSalesOrder.quote),
                 selectinload(CRMSalesOrder.deal))
        .order_by(CRMSalesOrder.created_at.desc())
    )).scalars().all()
    from services.doc_downloads import so_downloads   # Download column (2026-11-10)
    return templates.TemplateResponse("crm/sales_orders/list.html", {
        "request": request, "current_user": current_user, "orders": orders,
        "downloads": await so_downloads(db, orders),
    })


@router.get("/{so_id}", response_class=HTMLResponse)
async def sales_order_detail(
    request: Request, so_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        so = (await db.execute(
            select(CRMSalesOrder)
            .options(selectinload(CRMSalesOrder.contact), selectinload(CRMSalesOrder.quote),
                     selectinload(CRMSalesOrder.deal), selectinload(CRMSalesOrder.items))
            .where(CRMSalesOrder.id == so_id)
        )).scalar_one_or_none()
    except Exception:
        so = None
    if not so:
        return RedirectResponse(url="/crm/sales-orders?error=Sales+Order+not+found", status_code=302)
    from services.record_history import record_history   # History card (2026-11-09)
    _history = await record_history(db, so.id)
    return templates.TemplateResponse("crm/sales_orders/detail.html", {
        "history": _history,
        "request": request, "current_user": current_user, "so": so,
        "material_map": dict(MATERIAL_TYPES),
    })


@router.post("/{so_id}/notes")
async def sales_order_notes(
    request: Request, so_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Sales Order Notes (2026-11-23, Pankaj). Edit on Customer Deals; every
    change is kept in Notes History (services/notes_history.py)."""
    from fastapi import HTTPException
    from models.role_permissions import has_perm
    from services.audit_engine import audit
    role = getattr(current_user.role, "value", current_user.role)
    if not has_perm(role, "crm_sales_opp", "edit"):
        raise HTTPException(403, "Your role does not have Edit permission for Customer Deals.")
    so = (await db.execute(select(CRMSalesOrder).where(CRMSalesOrder.id == so_id))).scalar_one_or_none()
    if not so:
        return RedirectResponse(url="/crm/sales-orders?error=Sales+Order+not+found", status_code=302)
    form = await request.form()
    old = so.notes
    so.notes = (form.get("notes") or "").strip()[:5000] or None
    if so.notes != old:
        await audit(db, action="CRM_SO_NOTES_UPDATED", user=current_user, table_name="crm_sales_orders",
                    record_id=str(so.id), old_value={"notes": old}, new_value={"notes": so.notes}, request=request)
        await db.commit()
    return RedirectResponse(url=f"/crm/sales-orders/{so.id}?success=Notes+saved", status_code=302)


@router.get("/{so_id}/print", response_class=HTMLResponse)
async def print_sales_order(
    request: Request, so_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Printable Sales Order (2026-11-10, Download column). Company details:
    the Company Setting company of the quote's From Entity."""
    try:
        so = (await db.execute(
            select(CRMSalesOrder)
            .options(selectinload(CRMSalesOrder.contact), selectinload(CRMSalesOrder.quote),
                     selectinload(CRMSalesOrder.deal), selectinload(CRMSalesOrder.items))
            .where(CRMSalesOrder.id == so_id)
        )).scalar_one_or_none()
    except Exception:
        so = None
    if not so:
        return RedirectResponse(url="/crm/sales-orders?error=Sales+Order+not+found", status_code=302)
    from routers.settings import get_company_settings
    entity = (so.quote.from_entity if so.quote else None) or (so.deal.from_entity if so.deal else None)
    company = await get_company_settings(db, entity=entity)
    # Tax Invoice layout (2026-12-10, Pankaj) — services/doc_generic. Prices
    # only with Pricing on CRM Quotes, as before.
    from services.doc_generic import build_doc, party_lines, ship_block
    from templates_config import templates as _t
    _can = _t.env.globals.get("can")
    show_price = bool(_can(current_user, "crm_quotes", "pricing")) if _can else True
    c = so.contact
    _party = dict(heading="Bill To", name=(c.company_name if c else "") or "—",
                  lines=party_lines(attn=getattr(c, "contact_person", None), gstin=getattr(c, "gstin", None),
                                    address=getattr(c, "address", None), city=getattr(c, "city", None),
                                    state=getattr(c, "state", None), pincode=getattr(c, "pincode", None),
                                    phone=getattr(c, "phone", None), email=getattr(c, "email", None)))
    _ship = ship_block(so.quote, _party)   # Ship To follows the quotation (2026-12-10)
    _mat = dict(MATERIAL_TYPES)
    _lines = [dict(name=it.device_type or "—",
                   small=" · ".join(x for x in [_mat.get(it.material_type, it.material_type),
                                                (f"Grade {it.grade}" if it.grade else None), it.po_category, it.specs_note] if x),
                   hsn="8471", qty=it.quantity or 0, total=it.total_price or 0)
              for it in sorted(so.items or [], key=lambda x: (x.line_number or 0))]
    ctx = await build_doc(
        db, title="SALES ORDER", code=so.so_number, company=company,
        details=dict(heading="Sales Order Details", number=so.so_number, rows=[
            ("Date", so.so_date.strftime("%d/%m/%Y") if so.so_date else ""),
            ("Quote", so.quote.quote_number if so.quote else ""),
            ("Delivery By", so.expected_delivery_date.strftime("%d/%m/%Y") if so.expected_delivery_date else ""),
            ("Status", (so.status or "").replace("_", " ").title())]),
        bill_to=_party, ship_to=_ship, lines=_lines, party_state=getattr(c, "state", None),
        period={"title": "Delivery", "rows": [{"duration": "Expected", "start": so.so_date,
                                               "end": so.expected_delivery_date, "count": None}]},
        sections=[("Payment Terms", so.payment_terms),
                  ("Special Conditions", so.quote.special_conditions if so.quote else "")],
        notes=[so.notes or ""],
        declare="Order confirmed as per the quotation above. Prices include GST.",
        back_url=f"/crm/sales-orders/{so.id}", back_label="Back to Sales Order", show_price=show_price, policy_key="sales_order")
    return templates.TemplateResponse("docs/generic.html", dict(ctx, request=request, current_user=current_user))
