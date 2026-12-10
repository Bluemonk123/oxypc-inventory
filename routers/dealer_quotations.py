"""Dealer Quotations — a quotation document shared with a dealer, created from
the "Quotation" button on Dealer Management / Dealer Detail. Snapshots dealer
+ company details at creation time (so it stays accurate as a historical
document) and totals are always computed server-side from the submitted line
items, never trusted from the client."""
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, HTMLResponse, JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func

from database import get_db
from models.user import User
from models.dealers import Dealer
from models.dealer_quotation import DealerQuotation, DealerQuotationItem
from auth.dependencies import require_roles, verify_csrf, require_module_perm, get_current_user
from services.audit_engine import audit
from utils.timezone import app_now
from routers.company_settings import get_company_settings
from routers.dealers import SALES_ROLES

router = APIRouter(tags=["dealer_quotations"], dependencies=[Depends(verify_csrf)])
require_sales = require_roles(*SALES_ROLES)


def _to_decimal(value: str, default: str = "0") -> Decimal:
    try:
        return Decimal(value.strip()) if (value or "").strip() else Decimal(default)
    except InvalidOperation:
        return Decimal(default)


def _to_int(value: str, default: int = 0) -> int:
    try:
        return int(value.strip()) if (value or "").strip() else default
    except ValueError:
        return default


@router.post("/dealers/{dealer_id}/quotations")
async def create_dealer_quotation(
    request: Request,
    dealer_id: str,
    payment_terms: str = Form(default=""),
    additional_notes: str = Form(default=""),
    product_name: list[str] = Form(default=[]),
    model_name: list[str] = Form(default=[]),
    po_category: list[str] = Form(default=[]),
    quantity: list[str] = Form(default=[]),
    unit_price: list[str] = Form(default=[]),
    return_to: str = Form(default=""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_sales),
    _perm: User = Depends(require_module_perm("dealers", "add")),
):
    # 2026-10-27: the Quotations page's Add Quote opens this same modal and
    # sends return_to=/quotations so the user lands back there. Only that one
    # path is accepted (never an arbitrary URL).
    back = "/quotations" if return_to == "/quotations" else (
        _safe_back(return_to) if (return_to or "").startswith(("/dealers", "/crm/quotes", "/telecall")) else f"/dealers/{dealer_id}")
    dealer = (await db.execute(select(Dealer).where(Dealer.id == dealer_id))).scalar_one_or_none()
    if not dealer:
        return RedirectResponse(url=("/quotations" if back == "/quotations" else "/dealers") + "?error=Dealer+not+found", status_code=302)

    items = []
    total_quantity = 0
    total_price = Decimal("0")
    # Create Quotation modal (2026-11-16, Pankaj): Device Category, Make, Model
    # Name, CPU, CPU Gen, RAM, Storage, Grade, Qty, Unit / Total Price — the
    # same lines as CRM quotes (services/quote_lines.py). Older posts with
    # product_name[] still work below.
    from services.quote_lines import read_lines, title_of, spec_note
    form = await request.form()
    new_lines = read_lines(form) if (form.getlist("device_category") or form.getlist("device_category[]")) else []
    for i, ln in enumerate(new_lines):
        items.append({
            "product_name": " ".join(x for x in (ln["make"], ln["model_name"]) if x) or title_of(ln),
            "model_name": ln["model_name"], "po_category": ln["device_category"],
            "device_category": ln["device_category"], "make": ln["make"], "cpu": ln["cpu"], "cpu_gen": ln["cpu_gen"],
            "ram": ln["ram"], "storage": ln["storage"], "grade": ln["grade"],
            "quantity": ln["quantity"], "unit_price": ln["unit_price"], "total_price": ln["total_price"], "sort_order": i,
        })
        total_quantity += ln["quantity"]
        total_price += ln["total_price"]
    for i in range(0 if new_lines else len(product_name)):
        name = (product_name[i] or "").strip()
        if not name:
            continue
        qty = _to_int(quantity[i] if i < len(quantity) else "", 0)
        price = _to_decimal(unit_price[i] if i < len(unit_price) else "", "0")
        line_total = (Decimal(qty) * price).quantize(Decimal("0.01"))
        items.append({
            "product_name": name,
            "po_category": (po_category[i] if i < len(po_category) else "").strip() or None,
            "model_name": (model_name[i] if i < len(model_name) else "").strip() or None,
            "quantity": qty,
            "unit_price": price,
            "total_price": line_total,
            "sort_order": i,
        })
        total_quantity += qty
        total_price += line_total

    if not items:
        return RedirectResponse(url=f"{back}?error=Add+at+least+one+line+item", status_code=302)

    # QT-TELE-<MMYYYY><NNNN> (2026-11-10, utils/quote_numbers.py)
    from utils.quote_numbers import next_quote_number
    from utils.timezone import app_now
    quote_number = await next_quote_number(db, DealerQuotation.quote_number, "TELE", app_now().date())

    company = await get_company_settings(db)
    # Company Detail dropdown (2026-11-16): the chosen company profile
    _cid = (form.get("company_id") or "").strip()
    if _cid:
        from routers.settings import get_company_settings as _company_profile
        _cp = await _company_profile(db, _cid)
        if _cp.get("name"):
            company = {"company_name": _cp["name"], "company_address": _cp["address"], "company_gstin": _cp["gstin"],
                       "company_phone": _cp["phone"], "company_email": _cp["email"]}
    from datetime import datetime as _dt
    try:
        _qdate = _dt.strptime((form.get("quote_date") or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        _qdate = None
    # Expected Close Date (2026-12-08, Pankaj): optional, yyyy-mm-dd from the modal
    try:
        _close = _dt.strptime((form.get("expected_close_date") or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        _close = None

    # Lead (2026-12-09, Pankaj): "New lead" makes LD-TELE-<MMYYYY><NNNN> for this
    # dealer; "Existing lead" must be an open lead of the same dealer.
    from services.dealer_leads import next_lead_number, open_leads
    from models.dealer_lead import DealerLead
    _lead = None
    if (form.get("lead_mode") or "new").strip() == "existing":
        _lid = (form.get("lead_id") or "").strip()
        _lead = next((l for l in await open_leads(db, dealer.id) if str(l.id) == _lid), None)
        if _lead is None:
            return RedirectResponse(url=_with(back, "error", "Pick an open lead of this dealer, or choose New lead"), status_code=302)
    else:
        _lead = DealerLead(lead_number=await next_lead_number(db, app_now().date()), dealer_id=dealer.id,
                           created_by=current_user.username)
        db.add(_lead)
        await db.flush()

    quotation = DealerQuotation(
        quote_number=quote_number,
        dealer_id=dealer.id,
        customer_name=dealer.business_name,
        customer_type=dealer.dealer_type,
        dealer_phone=dealer.phone,
        dealer_email=dealer.email,
        dealer_address=dealer.address,
        dealer_gstin=dealer.gstin,
        company_name=company["company_name"] or None,
        company_address=company["company_address"] or None,
        company_gstin=company["company_gstin"] or None,
        company_phone=company["company_phone"] or None,
        company_email=company["company_email"] or None,
        payment_terms=payment_terms or None,
        additional_notes=additional_notes or None,
        quote_date=_qdate or app_now().date(),
        contact_type=((form.get("contact_type") or "dealer").strip() or "dealer")[:30],
        special_conditions=(form.get("special_conditions") or "").strip() or None,
        expected_close_date=_close,
        **__import__("services.ship_to", fromlist=["x"]).ship_fields(   # Ship To (2026-12-10)
            form.get("ship_to_different") or "", form.get("ship_address") or "",
            form.get("ship_city") or "", form.get("ship_state") or ""),
        lead_id=_lead.id,
        total_quantity=total_quantity,
        total_price=total_price,
        status="added",
        created_by=current_user.username,
    )
    db.add(quotation)
    await db.flush()

    for item in items:
        db.add(DealerQuotationItem(quotation_id=quotation.id, **item))

    await audit(
        db, user=current_user, action="DEALER_QUOTATION_CREATED",
        table_name="dealer_quotations", record_id=str(quotation.id),
        new_value={"dealer_id": str(dealer.id), "lead": _lead.lead_number, "total_quantity": total_quantity, "total_price": str(total_price)},
        request=request,
    )
    await db.commit()
    return RedirectResponse(url=f"{back}?success=Quotation+{quote_number}+created", status_code=302)


@router.get("/dealers/{dealer_id}/open-leads")
async def dealer_open_leads(
    dealer_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_sales),
):
    """Open leads of a dealer for the Create Quotation "Existing lead" dropdown
    (2026-12-09). Read-only."""
    import uuid as _uuid
    try:
        _uuid.UUID(str(dealer_id))
    except ValueError:
        return JSONResponse({"leads": []})
    from services.dealer_leads import open_leads
    return JSONResponse({"leads": [{"id": str(l.id), "number": l.lead_number} for l in await open_leads(db, dealer_id)]})


def _safe_back(return_to: str, default: str = "/quotations") -> str:
    """Only a local path (never another site) is used to come back."""
    rt = (return_to or "").strip()
    return rt if rt.startswith("/") and not rt.startswith("//") else default


def _with(url: str, key: str, msg: str) -> str:
    from urllib.parse import quote_plus
    return f"{url}{'&' if '?' in url else '?'}{key}={quote_plus(msg)}"


# ── Payments (2026-12-08, Pankaj) ────────────────────────────────────────────
# "Verify Payment" on an Approved quotation (Quotations page / Dealer Detail)
# sends it to the Payments card (Dealer Detail) and Quote Records (Accounts
# Dashboard) as Pending. The Add / Verify pop-up there records the Invoice/UTR
# number and payment date -> Payment Done, verified by whoever submitted it.

@router.post("/dealer-quotations/{quotation_id}/request-payment")
async def request_dealer_quotation_payment(
    request: Request,
    quotation_id: str,
    return_to: str = Form(default="/quotations"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_sales),
):
    back = _safe_back(return_to)
    q = (await db.execute(select(DealerQuotation).where(DealerQuotation.id == quotation_id))).scalar_one_or_none()
    if not q:
        return RedirectResponse(url=_with(back, "error", "Quotation not found"), status_code=302)
    if q.status != "approved":
        return RedirectResponse(url=_with(back, "error", f"{q.quote_number} is not Approved yet"), status_code=302)
    if q.payment_status:
        return RedirectResponse(url=_with(back, "error", f"{q.quote_number} is already in Payments"), status_code=302)
    q.payment_status = "pending"
    q.payment_requested_by = current_user.username
    q.payment_requested_at = app_now()
    await audit(db, user=current_user, action="DEALER_QUOTATION_PAYMENT_REQUESTED",
                table_name="dealer_quotations", record_id=str(q.id),
                new_value={"payment_status": "pending"}, notes=f"{q.quote_number} sent to Payments", request=request)
    await db.commit()
    return RedirectResponse(url=_with(back, "success", f"{q.quote_number} sent to Payments for verification"),
                            status_code=302)


@router.post("/dealer-quotations/{quotation_id}/record-payment")
async def record_dealer_quotation_payment(
    request: Request,
    quotation_id: str,
    payment_ref: str = Form(default=""),
    payment_date: str = Form(default=""),
    return_to: str = Form(default="/quotations"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from datetime import datetime as _dt
    back = _safe_back(return_to)
    q = (await db.execute(select(DealerQuotation).where(DealerQuotation.id == quotation_id))).scalar_one_or_none()
    if not q:
        return RedirectResponse(url=_with(back, "error", "Quotation not found"), status_code=302)
    # Payment first (2026-12-11, Pankaj): Verify Payment records it straight away on an
    # Added / Negotiation / Approved quotation (no separate "send to Payments" step).
    if q.payment_status == "done":
        return RedirectResponse(url=_with(back, "error", f"Payment for {q.quote_number} is already recorded"), status_code=302)
    if q.status in ("rejected", "expired"):
        return RedirectResponse(url=_with(back, "error", f"{q.quote_number} is {q.status}"), status_code=302)
    ref = (payment_ref or "").strip()[:100]
    if not ref:
        return RedirectResponse(url=_with(back, "error", "Enter the Invoice / UTR Number"), status_code=302)
    try:
        pdate = _dt.strptime((payment_date or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return RedirectResponse(url=_with(back, "error", "Enter the Payment Date"), status_code=302)
    if pdate > app_now().date():
        return RedirectResponse(url=_with(back, "error", "Payment Date can't be in the future"), status_code=302)
    _was = q.payment_status
    q.payment_ref, q.payment_date, q.payment_status = ref, pdate, "done"
    q.payment_verified_by, q.payment_verified_at = current_user.username, app_now()
    if not q.payment_requested_by:
        q.payment_requested_by, q.payment_requested_at = current_user.username, app_now()
    await audit(db, user=current_user, action="DEALER_QUOTATION_PAYMENT_VERIFIED",
                table_name="dealer_quotations", record_id=str(q.id),
                old_value={"payment_status": _was},
                new_value={"payment_status": "done", "payment_ref": ref, "payment_date": pdate.isoformat()},
                notes=f"{q.quote_number}: Invoice/UTR {ref}, paid {pdate.strftime('%d-%m-%Y')}", request=request)
    await db.commit()
    _next = " — sent to the Telecaller Board for approval" if q.status in ("added", "negotiation") else ""
    return RedirectResponse(url=_with(back, "success", f"Payment recorded for {q.quote_number}{_next}"), status_code=302)


# ── Status (2026-11-10, Pankaj) ──────────────────────────────────────────────
# Added -> Negotiation -> Approved / Rejected (Level 1, TeleSales Dashboard) or
# Expired. Negotiation / Expired are set from the Quotations table; Approve /
# Reject only by the creator's Report To hierarchy (or admin).

@router.post("/dealer-quotations/{quotation_id}/status")
async def set_dealer_quotation_status(
    request: Request,
    quotation_id: str,
    new_status: str = Form(...),
    return_to: str = Form(default="/quotations"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_sales),
):
    back = _safe_back(return_to)
    quotation = (await db.execute(
        select(DealerQuotation).where(DealerQuotation.id == quotation_id))).scalar_one_or_none()
    if not quotation:
        return RedirectResponse(url=_with(back, "error", "Quotation not found"), status_code=302)
    allowed = {"added": ("negotiation", "expired"), "negotiation": ("expired",)}
    if new_status not in allowed.get(quotation.status, ()):
        return RedirectResponse(url=_with(back, "error", f"{quotation.quote_number} cannot move to {new_status.title()}"),
                                status_code=302)
    old = quotation.status
    quotation.status = new_status
    await audit(db, user=current_user, action="DEALER_QUOTATION_STATUS",
                table_name="dealer_quotations", record_id=str(quotation.id),
                old_value={"status": old}, new_value={"status": new_status}, request=request)
    await db.commit()
    return RedirectResponse(url=_with(back, "success", f"{quotation.quote_number} moved to {new_status.title()}"),
                            status_code=302)


@router.post("/dealer-quotations/{quotation_id}/decision")
async def decide_dealer_quotation(
    request: Request,
    quotation_id: str,
    decision: str = Form(...),          # approve / reject
    return_to: str = Form(default="/telesales-dashboard"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_sales),
):
    """Level 1 approval: admin, or anyone above the creator in Report To."""
    from services.report_chain import can_approve
    from utils.timezone import app_now
    back = _safe_back(return_to, "/telesales-dashboard")
    quotation = (await db.execute(
        select(DealerQuotation).where(DealerQuotation.id == quotation_id))).scalar_one_or_none()
    if not quotation:
        return RedirectResponse(url=_with(back, "error", "Quotation not found"), status_code=302)
    if quotation.status not in ("added", "negotiation") or decision not in ("approve", "reject"):
        return RedirectResponse(url=_with(back, "error", f"{quotation.quote_number} is not waiting for approval"),
                                status_code=302)
    if quotation.payment_status != "done":   # payment first (2026-12-11, Pankaj)
        return RedirectResponse(url=_with(back, "error", f"{quotation.quote_number}: payment not verified yet"), status_code=302)
    if not await can_approve(db, current_user, quotation.created_by):
        return RedirectResponse(url=_with(back, "error", "Only the creator's Report To managers can approve this quotation"),
                                status_code=302)
    old = quotation.status
    quotation.status = "approved" if decision == "approve" else "rejected"
    quotation.confirmed_by = current_user.username      # Level 1 decision by / at
    quotation.confirmed_at = app_now()
    await audit(db, user=current_user, action="DEALER_QUOTATION_" + ("APPROVED" if decision == "approve" else "REJECTED"),
                table_name="dealer_quotations", record_id=str(quotation.id),
                old_value={"status": old}, new_value={"status": quotation.status, "level": 1}, request=request)
    await db.commit()
    return RedirectResponse(url=_with(back, "success", f"{quotation.quote_number} {quotation.status}"), status_code=302)


@router.get("/dealer-quotations/{quotation_id}", response_class=HTMLResponse)
async def dealer_quotation_detail(
    request: Request,
    quotation_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_sales),
):
    """Telecalling Quotation detail page (2026-11-10, Pankaj): dealer, lines,
    status, Level 1 decision, Download once approved, History."""
    try:
        quotation = (await db.execute(
            select(DealerQuotation).where(DealerQuotation.id == quotation_id))).scalar_one_or_none()
    except Exception:
        quotation = None
    if not quotation:
        return RedirectResponse(url="/quotations?error=Quotation+not+found", status_code=302)
    items = (await db.execute(select(DealerQuotationItem).where(DealerQuotationItem.quotation_id == quotation.id)
                              .order_by(DealerQuotationItem.sort_order))).scalars().all()
    from services.report_chain import can_approve
    from services.record_history import record_history
    creator_name = (await db.execute(select(User.full_name).where(User.username == quotation.created_by))).scalar_one_or_none()
    from templates_config import templates
    return templates.TemplateResponse("dealers/quotation_detail.html", {
        "request": request, "current_user": current_user, "q": quotation, "items": items,
        "creator_name": creator_name,
        "can_decide": quotation.status in ("added", "negotiation") and await can_approve(db, current_user, quotation.created_by),
        "history": await record_history(db, quotation.id),
    })


@router.get("/dealer-quotations/{quotation_id}/print", response_class=HTMLResponse)
async def print_dealer_quotation(
    request: Request,
    quotation_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_sales),
):
    """Download "Quote" (2026-11-10): printable quotation, only once approved."""
    quotation = (await db.execute(
        select(DealerQuotation).where(DealerQuotation.id == quotation_id))).scalar_one_or_none()
    if not quotation or quotation.status != "approved":
        return RedirectResponse(url="/quotations?error=" + ("Quotation+not+found" if not quotation else
                                "Only+approved+quotations+can+be+downloaded"), status_code=302)
    items = (await db.execute(select(DealerQuotationItem).where(DealerQuotationItem.quotation_id == quotation.id)
                              .order_by(DealerQuotationItem.sort_order))).scalars().all()
    # Company details: the Company Setting company of the creator's entity
    # (2026-11-10); the details saved on the quotation are the fallback.
    creator_entity = (await db.execute(select(User.entity).where(User.username == quotation.created_by))).scalar_one_or_none()
    company = None
    if creator_entity:
        from routers.settings import get_company_settings as _gcs
        from models.company import Company
        if (await db.execute(select(Company.id).where(Company.is_active == True, Company.company_entity == creator_entity))).first():
            company = await _gcs(db, entity=creator_entity)
    if not company:
        company = {"name": quotation.company_name or "", "address": quotation.company_address or "",
                   "gstin": quotation.company_gstin or "", "phone": quotation.company_phone or "",
                   "email": quotation.company_email or ""}
    from templates_config import templates
    # Tax Invoice layout (2026-12-10, Pankaj) — services/doc_generic. GST state
    # from the dealer's saved State.
    from services.doc_generic import build_doc, party_lines, ship_block
    from models.dealers import Dealer as _Dealer
    _dl = (await db.execute(select(_Dealer).where(_Dealer.id == quotation.dealer_id))).scalar_one_or_none() \
        if quotation.dealer_id else None
    _dstate = getattr(_dl, "state", None)
    _party = dict(heading="Bill To", name=quotation.customer_name or "—",
                  lines=party_lines(gstin=quotation.dealer_gstin, address=quotation.dealer_address,
                                    city=getattr(_dl, "city", None), state=_dstate,
                                    phone=quotation.dealer_phone, email=quotation.dealer_email))
    # Product column (2026-12-11, Pankaj): "<Make> <Model Name>" in bold, the picked
    # hardware specs under it (like the Tax Invoice) — no separate Model Name column.
    def _title(it):
        model = it.model_name or it.product_name or ""
        make = it.make or (it.product_name if it.model_name and it.product_name != it.model_name else "")
        if make and model.lower().startswith(make.lower()):
            make = ""
        return " ".join(x for x in [make, model] if x) or "—"
    def _specs(it):
        sp = " · ".join(x for x in [it.cpu, it.cpu_gen, it.ram, it.storage] if x)
        return sp or (it.device_category or "")
    _lines = [dict(name=_title(it), small=_specs(it), hsn="8471", qty=it.quantity or 0, total=it.total_price or 0)
              for it in items]
    ctx = await build_doc(
        db, title="QUOTATION", code=quotation.quote_number, company=company,
        details=dict(heading="Quotation Details", number=quotation.quote_number, rows=[
            ("Date", quotation.quote_date.strftime("%d/%m/%Y") if quotation.quote_date else ""),
            ("Close By", quotation.expected_close_date.strftime("%d/%m/%Y") if quotation.expected_close_date else "")]),
        bill_to=_party, ship_to=ship_block(quotation, _party), lines=_lines, party_state=_dstate,
        period={"title": "Quotation Validity", "rows": [{"duration": "Valid", "start": quotation.quote_date,
                                                         "end": quotation.expected_close_date, "count": None}]},
        sections=[("Payment Terms", quotation.payment_terms), ("Special Conditions", quotation.special_conditions)],
        notes=[quotation.additional_notes or ""],
        declare="This quotation is valid until the date shown. Prices include GST.",
        back_url=f"/dealer-quotations/{quotation.id}", back_label="Back to Quotation", policy_key="dealer_quote")
    return templates.TemplateResponse("docs/generic.html", dict(ctx, request=request, current_user=current_user))


@router.post("/dealer-quotations/{quotation_id}/delete")
async def delete_dealer_quotation(
    request: Request,
    quotation_id: str,
    return_to: str = Form(default="/dealers"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_sales),
):
    quotation = (await db.execute(
        select(DealerQuotation).where(DealerQuotation.id == quotation_id)
    )).scalar_one_or_none()
    if not quotation:
        return RedirectResponse(url=f"{return_to}?error=Quotation+not+found", status_code=302)

    await audit(
        db, user=current_user, action="DEALER_QUOTATION_DELETED",
        table_name="dealer_quotations", record_id=str(quotation.id),
        old_value={"status": quotation.status, "dealer_id": str(quotation.dealer_id)},
        request=request,
    )
    await db.delete(quotation)
    await db.commit()
    sep = "&" if "?" in return_to else "?"
    return RedirectResponse(url=f"{return_to}{sep}success=Quotation+deleted", status_code=302)
