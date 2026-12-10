# routers/settings.py
"""Company Setting — admin can define multiple company profiles, each usable
as the "Company Details" on Quote/PO generation (Account, Buyer Deal, Supplier
Deal detail pages). Application Timezone used to live on this page — it now
lives on Attendance Config (routers/attendance_group_config.py) only."""
import uuid
from urllib.parse import quote
from fastapi import APIRouter, Depends, File, Form, Request, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select, update, and_, or_
from sqlalchemy.ext.asyncio import AsyncSession

from templates_config import templates
from database import get_db
from auth.dependencies import get_current_user, verify_csrf
from models.user import User, UserRole
from models.company import Company
from utils.master_data import entity_values

router = APIRouter(prefix="/settings", tags=["settings"])


async def get_company_settings(db: AsyncSession, company_id: str = None, entity: str = None) -> dict:
    """Load a company profile dict. If company_id is given, fetch that row;
    else (2026-11-10) the active company whose Entity matches `entity` (a
    record's From Entity); otherwise the first active company (back-compat for
    any caller that hasn't been updated to pass a specific company_id yet)."""
    company = None
    if company_id:
        try:
            company = await db.get(Company, uuid.UUID(company_id))
        except (ValueError, TypeError):
            company = None
    if not company and entity:
        company = (await db.execute(
            select(Company).where(Company.is_active == True, Company.company_entity == entity)
            .order_by(Company.created_at)
        )).scalars().first()
    if not company:
        company = (await db.execute(
            select(Company).where(Company.is_active == True).order_by(Company.created_at)
        )).scalars().first()
    if not company:
        return {"name": "", "address": "", "gstin": "", "state": "", "state_code": "", "phone": "", "email": ""}
    return {
        "id": str(company.id),
        "name": company.company_name or "",
        "address": company.company_address or "",
        "gstin": company.company_gstin or "",
        "state": company.company_state or "",
        "state_code": company.company_state_code or "",
        "phone": company.company_phone or "",
        "email": company.company_email or "",
    }


@router.get("", response_class=HTMLResponse)
async def settings_page(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role != UserRole.admin:
        return RedirectResponse(url="/?error=Admin+only", status_code=302)
    companies = (await db.execute(
        select(Company).where(Company.is_active == True).order_by(Company.created_at.desc())
    )).scalars().all()

    edit_company = None
    edit_id = request.query_params.get("edit")
    if edit_id:
        try:
            edit_company = await db.get(Company, uuid.UUID(edit_id))
        except (ValueError, TypeError):
            edit_company = None

    from services.company_branding import branding
    brand = {str(c.id): await branding(db, c.id) for c in companies}
    if edit_company and str(edit_company.id) not in brand:
        brand[str(edit_company.id)] = await branding(db, edit_company.id)
    return templates.TemplateResponse("admin/settings.html", {
        "request": request, "current_user": current_user,
        "companies": companies, "edit_company": edit_company, "brand": brand,
        "error": request.query_params.get("error"),
        "entity_choices": await entity_values(db),
        "account_types": __import__("services.company_branding", fromlist=["ACCOUNT_TYPES"]).ACCOUNT_TYPES,
        "success": request.query_params.get("success"),
        "india_states": sorted({st for ss in __import__("models.master", fromlist=["INDIA_ZONE_DEFAULTS"]).INDIA_ZONE_DEFAULTS.values() for st in ss}),
        # Dispatch Locations card (2026-12-10): all, switched-off ones too
        "dispatch_locations": (await db.execute(select(__import__("models.dispatch_location", fromlist=["DispatchLocation"]).DispatchLocation)
                                                .order_by(__import__("models.dispatch_location", fromlist=["DispatchLocation"]).DispatchLocation.business_name))).scalars().all(),
    })


@router.post("")
async def save_company(
    request: Request,
    _csrf: None = Depends(verify_csrf),
    company_id: str = Form(""),
    company_name: str = Form(...),
    company_entity: str = Form(""),
    company_address: str = Form(""),
    company_gstin: str = Form(""),
    company_state: str = Form(""),
    company_state_code: str = Form(""),
    company_phone: str = Form(""),
    company_email: str = Form(""),
    payment_terms: str = Form(""),
    bank_name: str = Form(""),
    account_number: str = Form(""),
    account_holder: str = Form(""),
    account_type: str = Form(""),
    ifsc: str = Form(""),
    remove_logo: str = Form(""),
    logo: UploadFile = File(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role != UserRole.admin:
        return RedirectResponse(url="/?error=Admin+only", status_code=302)

    # Logo (2026-12-01, Pankaj): PNG / JPG / WEBP, 2 MB — checked before saving anything.
    from services import company_branding as cb
    logo_data = b""
    if logo is not None and getattr(logo, "filename", ""):
        logo_data = await logo.read()
        why = cb.logo_problem(logo_data, logo.filename)
        if why:
            back = f"/settings?edit={company_id.strip()}&" if company_id.strip() else "/settings?"
            return RedirectResponse(url=back + "error=" + quote(why), status_code=302)

    company = None
    if company_id.strip():
        try:
            company = await db.get(Company, uuid.UUID(company_id.strip()))
        except (ValueError, TypeError):
            company = None
        if not company:
            raise HTTPException(404, "Company not found")

    synced = None
    if company:
        # Old values, to find dealer quotations (they keep no company link).
        old_name, old_gstin = company.company_name, company.company_gstin
        company.company_name = company_name.strip()
        company.company_entity = company_entity.strip() or None
        company.company_address = company_address.strip() or None
        company.company_gstin = company_gstin.strip() or None
        company.company_state = company_state.strip() or None
        company.company_state_code = company_state_code.strip() or None
        company.company_phone = company_phone.strip() or None
        company.company_email = company_email.strip() or None
        synced = await _sync_documents(db, company, old_name, old_gstin)
        msg = "Company updated"
        if synced and sum(synced.values()):
            msg += " — existing documents updated: " + ", ".join(
                f"{k} {v}" for k, v in synced.items() if v)
        msg = quote(msg)
    else:
        company = Company(
            company_name=company_name.strip(),
            company_entity=company_entity.strip() or None,
            company_address=company_address.strip() or None,
            company_gstin=company_gstin.strip() or None,
            company_state=company_state.strip() or None,
            company_state_code=company_state_code.strip() or None,
            company_phone=company_phone.strip() or None,
            company_email=company_email.strip() or None,
            created_by=current_user.username,
        )
        db.add(company)
        msg = "Company+added"

    await db.flush()          # a new company needs its id for the logo / terms rows
    if remove_logo == "1":
        await cb.remove_logo(db, company.id, current_user.username)
    if logo_data:
        await cb.save_logo(db, company.id, logo_data, current_user.username)
    await cb.save_terms(db, company.id, payment_terms, current_user.username)
    await cb.save_bank(db, company.id, {"bank_name": bank_name, "account_number": account_number,
                                        "account_holder": account_holder, "account_type": account_type,
                                        "ifsc": ifsc}, current_user.username)

    if synced is not None:
        from services.audit_engine import audit
        await audit(db, user=current_user, action="COMPANY_UPDATED_DOCS_SYNCED", table_name="companies",
                    record_id=str(company.id),
                    new_value={"company": company.company_name, "documents_updated": synced},
                    request=request)
    await db.commit()
    return RedirectResponse(url=f"/settings?success={msg}", status_code=302)


async def _sync_documents(db: AsyncSession, company: Company, old_name, old_gstin) -> dict:
    """Copy this company's current details onto every existing document that
    carries its own copy of them (2026-10-22, on request: an edit in Company
    Setting must correct ALL documents, past ones included).

    Sales (Tax Invoice / Delivery Challan), Rentals and Scrap Sales are linked
    by company id; rows with no company id but the company's OLD name+GSTIN are
    included too. Dealer quotations have no company link, so they're matched
    on the old name + GSTIN. Returns {document type: rows updated}."""
    from models.sales import Sale
    from models.rental import RentalRecord
    from models.scrap_sale import ScrapSale
    from models.dealer_quotation import DealerQuotation

    c = company

    def _match(id_col, name_col, gstin_col):
        by_old = and_(id_col.is_(None), name_col == old_name,
                      gstin_col.is_(None) if old_gstin is None else gstin_col == old_gstin)
        return or_(id_col == c.id, by_old)

    counts = {}
    r = await db.execute(update(Sale).where(_match(Sale.company_id, Sale.company_name, Sale.company_gstin))
                         .values(company_id=c.id, company_name=c.company_name, company_address=c.company_address,
                                 company_gstin=c.company_gstin, company_state=c.company_state,
                                 company_state_code=c.company_state_code, company_phone=c.company_phone,
                                 company_email=c.company_email)
                         .execution_options(synchronize_session=False))
    counts["Sales"] = r.rowcount or 0
    r = await db.execute(update(RentalRecord)
                         .where(_match(RentalRecord.billing_company_id, RentalRecord.billing_entity_name,
                                       RentalRecord.billing_entity_gstin))
                         .values(billing_company_id=c.id, billing_entity_name=c.company_name,
                                 billing_entity_address=c.company_address, billing_entity_gstin=c.company_gstin,
                                 billing_entity_state=c.company_state, billing_entity_phone=c.company_phone,
                                 billing_entity_email=c.company_email)
                         .execution_options(synchronize_session=False))
    counts["Rentals"] = r.rowcount or 0
    r = await db.execute(update(ScrapSale)
                         .where(_match(ScrapSale.company_id, ScrapSale.entity_name, ScrapSale.entity_gstin))
                         .values(company_id=c.id, entity_name=c.company_name, entity_address=c.company_address,
                                 entity_gstin=c.company_gstin, entity_state=c.company_state,
                                 entity_phone=c.company_phone, entity_email=c.company_email)
                         .execution_options(synchronize_session=False))
    counts["Scrap Sales"] = r.rowcount or 0
    dq_match = and_(DealerQuotation.company_name == old_name,
                    DealerQuotation.company_gstin.is_(None) if old_gstin is None
                    else DealerQuotation.company_gstin == old_gstin)
    r = await db.execute(update(DealerQuotation).where(dq_match)
                         .values(company_name=c.company_name, company_address=c.company_address,
                                 company_gstin=c.company_gstin,
                                 company_phone=(c.company_phone or None) and c.company_phone[:20],
                                 company_email=c.company_email)
                         .execution_options(synchronize_session=False))
    counts["Dealer Quotations"] = r.rowcount or 0
    return counts


@router.post("/{company_id}/delete")
async def delete_company(
    company_id: str,
    request: Request,
    _csrf: None = Depends(verify_csrf),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role != UserRole.admin:
        return RedirectResponse(url="/?error=Admin+only", status_code=302)
    try:
        cid = uuid.UUID(company_id)
    except ValueError:
        raise HTTPException(404, "Company not found")
    company = await db.get(Company, cid)
    if not company:
        raise HTTPException(404, "Company not found")
    company.is_active = False
    await db.commit()
    return RedirectResponse(url="/settings?success=Company+removed", status_code=302)


# ── Dispatch Locations (2026-12-10, Pankaj) ──────────────────────────────────
# "Dispatch From" on New Sale / Tag Sale / Rental form and on the printed
# documents. One modal adds or edits (location_id empty = new); a location is
# switched off, never deleted (old documents keep their copy anyway).
@router.post("/dispatch-locations")
async def save_dispatch_location(
    request: Request,
    _csrf: None = Depends(verify_csrf),
    location_id: str = Form(""),
    business_name: str = Form(...),
    address: str = Form(""),
    state: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from models.dispatch_location import DispatchLocation
    from models.role_permissions import has_perm
    from services.audit_engine import audit
    _role = getattr(current_user.role, "value", None) or str(current_user.role)
    if current_user.role != UserRole.admin and not has_perm(_role, "company_settings", "edit"):
        return RedirectResponse(url="/settings?error=" + quote("Not allowed"), status_code=302)
    name = (business_name or "").strip()[:200]
    if not name:
        return RedirectResponse(url="/settings?error=" + quote("Business Name is required"), status_code=302)
    loc = None
    if location_id:
        try:
            loc = await db.get(DispatchLocation, uuid.UUID(location_id))
        except (ValueError, TypeError):
            loc = None
        if loc is None:
            return RedirectResponse(url="/settings?error=" + quote("Location not found"), status_code=302)
    old = {"business_name": loc.business_name, "address": loc.address, "state": loc.state} if loc else None
    if loc is None:
        loc = DispatchLocation(created_by=current_user.username)
        db.add(loc)
    loc.business_name = name
    loc.address = (address or "").strip() or None
    loc.state = (state or "").strip()[:100] or None
    await db.flush()
    await audit(db, user=current_user, action="DISPATCH_LOCATION_EDITED" if old else "DISPATCH_LOCATION_ADDED",
                table_name="dispatch_locations", record_id=str(loc.id), old_value=old,
                new_value={"business_name": loc.business_name, "address": loc.address, "state": loc.state},
                request=request)
    await db.commit()
    return RedirectResponse(url="/settings?success=" + quote(f"Dispatch location {'updated' if old else 'added'}: {name}")
                            + "#dispatchLocations", status_code=302)


@router.post("/dispatch-locations/{location_id}/toggle")
async def toggle_dispatch_location(
    request: Request,
    location_id: str,
    _csrf: None = Depends(verify_csrf),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from models.dispatch_location import DispatchLocation
    from models.role_permissions import has_perm
    from services.audit_engine import audit
    _role = getattr(current_user.role, "value", None) or str(current_user.role)
    if current_user.role != UserRole.admin and not has_perm(_role, "company_settings", "edit"):
        return RedirectResponse(url="/settings?error=" + quote("Not allowed"), status_code=302)
    try:
        loc = await db.get(DispatchLocation, uuid.UUID(location_id))
    except (ValueError, TypeError):
        loc = None
    if loc is None:
        return RedirectResponse(url="/settings?error=" + quote("Location not found"), status_code=302)
    loc.is_active = not (loc.is_active is not False)
    await audit(db, user=current_user, action="DISPATCH_LOCATION_TOGGLED", table_name="dispatch_locations",
                record_id=str(loc.id), new_value={"business_name": loc.business_name, "is_active": loc.is_active},
                request=request)
    await db.commit()
    return RedirectResponse(url="/settings?success=" + quote(f"{loc.business_name} {'switched on' if loc.is_active else 'switched off'}")
                            + "#dispatchLocations", status_code=302)
