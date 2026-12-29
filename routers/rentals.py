from utils.price_export import blank_prices as _blank_prices, can_view_prices as _cvp_r   # Pricing View (2026-11-03)
"""Rentals (2026-10-22).

New Rental: search + tick Ready to Sale tags (or upload a tags CSV), pick the
Billing Entity (Company Setting), Billing To (Business / Individual customer),
duration (number + unit + start date), price (prefilled with the tags' total
Min Selling Price, editable) and notes. Submitting moves the tags
Ready to Sale -> On Rent and adds a row to Rental Records.

Rental Records: list with Summary (printable / Save as PDF) and Tags CSV
downloads; Mark Returned / Cancel move the tags back to Ready to Sale.

Server-side rules (financial-snapshot pattern): quantity and suggested price
are recomputed from the tags on submit (client totals ignored); the rental
number is generated here; Billing Entity details are copied onto the record.
Module key "rentals" — off by default in the permission matrix.
"""
from utils.price_export import price_export_block as _price_block   # Pricing Export (2026-11-03)
import calendar
import csv
import io
import uuid as _uuid
from utils.price_export import strip_price_columns as _strip_prices   # Pricing Export (2026-11-03)
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import require_module_perm, verify_csrf
from database import get_db
from models.company import Company
from models.device import STAGE_LABELS, Device, DeviceStage, StageMovement
from models.lot import Lot
from models.rental import (BILL_TYPES, DURATION_UNITS, RENTAL_STATUSES, RETURN_DECISIONS, DUE_DECISIONS, RentalItem,
                           RentalRecord, RentalReturn, RentalReturnItem)
from models.user import User
from services.audit_engine import audit
from services.ready_pricing import load_ready_rates, tag_min_price, unit_price
from templates_config import templates
from utils.csv_decode import decode_csv_bytes
from utils.timezone import app_now, app_today

router = APIRouter(prefix="/rentals", tags=["rentals"], dependencies=[Depends(verify_csrf)])
allowed = require_module_perm("rentals")
can_delete = require_module_perm("rentals", "edit")   # Delete = Edit permission (admin always)

_UNIT_LABELS = dict(DURATION_UNITS)
_GRADE_ORDER = ["A", "B", "C", "D", "E", "NG"]


# ── helpers ──────────────────────────────────────────────────────────────────

def _ram(d) -> str:
    return f"{d.ram_gb} GB" if d.ram_gb else ""


def _storage(d) -> str:
    if not d.storage_gb:
        return ""
    return f"{d.storage_gb} GB" + (f" {d.storage_type.strip()}" if (d.storage_type or "").strip() else "")


def _grade(d) -> str:
    g = getattr(d.grade, "value", d.grade) if d.grade else ""
    return g or ""


def _tag_json(d, min_price, rented_in=None) -> dict:
    return {
        "barcode": d.barcode, "serial": d.serial_no or "", "make": d.brand or "", "model": d.model or "",
        "cpu": (d.cpu or "").strip(), "gen": (d.generation or "").strip(),
        "ram": _ram(d), "storage": _storage(d), "grade": _grade(d),
        "min_price": float(min_price) if min_price is not None else None,
        "held": bool(d.is_blocked) or d.assigned_to_user_id is not None,
    }


async def _ready_tags(db: AsyncSession, barcodes=None, q: str = "", limit: int = 0):
    """Rentable, non-trashed tags with their Min Selling Price (saved Set
    price, else the Ready to Sale formula). By barcodes (case-insensitive) or a
    search term (tag / serial / make / model).
    Any stage (2026-11-28, Pankaj) except one already On Rent or Sold."""
    rates = await load_ready_rates(db)
    query = (select(Device, Lot.buying_price, Lot.qty)
             .outerjoin(Lot, Device.lot_id == Lot.id)
             .where(Device.current_stage.notin_([DeviceStage.on_rent, DeviceStage.sold]),
                    Device.is_trashed.isnot(True)))
    if barcodes is not None:
        keys = list({b.strip().upper() for b in barcodes if b and b.strip()})
        if not keys:
            return []
        rows = []
        for i in range(0, len(keys), 5000):
            rows += (await db.execute(query.where(func.upper(Device.barcode).in_(keys[i:i + 5000])))).all()
    else:
        like = f"%{q.strip()}%"
        rows = (await db.execute(
            query.where(or_(Device.barcode.ilike(like), Device.serial_no.ilike(like),
                            Device.brand.ilike(like), Device.model.ilike(like)))
            .order_by(Device.barcode).limit(limit or 50))).all()
    # Repair cost per tag (2026-10-29) — same Min Selling Price as Ready for Sale.
    from services.repair_cost import load_repair_rates, worked_l34_paint_ids
    _rr = await load_repair_rates(db)
    _worked, _l34, _paint = await worked_l34_paint_ids(db, [d.id for d, *_ in rows])
    out = []
    for d, buying, qty in rows:
        if d.min_selling_price is not None:
            mp = Decimal(d.min_selling_price)
        else:
            mp = tag_min_price(unit_price(d, buying, qty), rates,
                               _rr.cost(d, str(d.id) in _worked, str(d.id) in _l34, had_paint=str(d.id) in _paint))
        out.append((d, mp))
    return out


async def _lookup(db: AsyncSession, barcodes: list) -> dict:
    """Details for the given tags, plus which were not found / not Ready to Sale."""
    wanted = []
    seen = set()
    for b in barcodes:
        k = (b or "").strip()
        if k and k.upper() not in seen:
            seen.add(k.upper())
            wanted.append(k)
    found = await _ready_tags(db, barcodes=wanted)
    found_keys = {d.barcode.upper() for d, _ in found}
    missing = [b for b in wanted if b.upper() not in found_keys]
    not_ready, not_found = [], []
    if missing:
        stage_of = {bc.upper(): st for bc, st in (await db.execute(
            select(Device.barcode, Device.current_stage)
            .where(func.upper(Device.barcode).in_([m.upper() for m in missing]))
        )).all()}
        for m in missing:
            st = stage_of.get(m.upper())
            if st is None:
                not_found.append(m)
            else:
                not_ready.append({"barcode": m, "stage": STAGE_LABELS.get(st, getattr(st, "value", str(st)))})
    return {"tags": [_tag_json(d, mp) for d, mp in found], "not_found": not_found, "not_ready": not_ready}


def _end_date(start: date, value: int, unit: str) -> date:
    """Last day of the rental (inclusive): start + duration - 1 day."""
    if unit == "days":
        return start + timedelta(days=value - 1)
    months = value * (12 if unit == "years" else 1)
    y, m = divmod(start.month - 1 + months, 12)
    y, m = start.year + y, m + 1
    day = min(start.day, calendar.monthrange(y, m)[1])
    return date(y, m, day) - timedelta(days=1)


def _duration_text(r) -> str:
    unit = _UNIT_LABELS.get(r.duration_unit, r.duration_unit)
    if r.duration_value == 1:
        unit = unit.rstrip("s")
    return f"{r.duration_value} {unit}"


def _model_summary(items) -> list:
    """One row per Make + Model + CPU + Gen + RAM + Storage, with grade counts."""
    groups: dict = {}
    for it in items:
        key = ((it["make"] or "").strip(), (it["model"] or "").strip(), it["cpu"], it["gen"], it["ram"], it["storage"])
        g = groups.setdefault(key, {"make": key[0], "model": key[1], "cpu": key[2], "gen": key[3],
                                    "ram": key[4], "storage": key[5], "qty": 0, "grades": {}, "min_total": Decimal("0")})
        g["qty"] += 1
        gr = it["grade"] or "NG"
        g["grades"][gr] = g["grades"].get(gr, 0) + 1
        if it.get("min_price") is not None:
            g["min_total"] += Decimal(str(it["min_price"]))
    out = sorted(groups.values(), key=lambda g: (-g["qty"], g["model"]))
    for g in out:
        g["grades"] = [(k, g["grades"][k]) for k in _GRADE_ORDER if g["grades"].get(k)]
    return out


def _entity(r, company=None) -> dict:
    """Billing Entity details to SHOW for a rental — LIVE from Company Setting
    (2026-10-22, on request), so an edit there shows on every rental, past ones
    included. The copy saved on the rental is used only if the company row is
    gone."""
    if company is not None:
        return {"name": company.company_name or "", "address": company.company_address or "",
                "gstin": company.company_gstin or "", "state": company.company_state or "",
                "phone": company.company_phone or "", "email": company.company_email or ""}
    return {"name": r.billing_entity_name or "", "address": r.billing_entity_address or "",
            "gstin": r.billing_entity_gstin or "", "state": r.billing_entity_state or "",
            "phone": r.billing_entity_phone or "", "email": r.billing_entity_email or ""}


async def _rental_brand(db, r, company=None) -> dict:
    """Billing company's logo + Payment Terms for the printed documents
    (2026-12-01, same as the Tax Invoice); the logo inline so Save as PDF keeps it."""
    from services.company_branding import branding
    try:
        return await branding(db, (company.id if company is not None else None) or r.billing_company_id, inline=True)
    except Exception:
        return {"logo_url": "", "payment_terms": ""}


async def _companies_by_id(db, rentals) -> dict:
    ids = list({r.billing_company_id for r in rentals if r.billing_company_id})
    if not ids:
        return {}
    return {c.id: c for c in (await db.execute(select(Company).where(Company.id.in_(ids)))).scalars().all()}


def _model_line(g) -> str:
    """'Dell Latitude 5420 i5 11th 16 GB 256 GB x2' — one Model Summary row as text."""
    return " ".join(f"{g['make']} {g['model']} {g['cpu']} {g['gen']} {g['ram']} {g['storage']}".split()) + f" x{g['qty']}"


def _item_dict(it: RentalItem) -> dict:
    return {"barcode": it.barcode, "make": it.make or "", "model": it.model or "", "cpu": it.cpu or "",
            "gen": it.generation or "", "ram": it.ram or "", "storage": it.storage or "",
            "grade": it.grade or "", "min_price": float(it.min_selling_price) if it.min_selling_price is not None else None}


async def _next_rental_number(db: AsyncSession, kind: str = "rental") -> str:
    # Returnables get their own series RTB-<year>-NNNN (2026-12-01, Pankaj);
    # Rentals stay RNT-<year>-NNNN.
    year = app_today().year
    prefix = f"{'RTB' if kind == 'returnable' else 'RNT'}-{year}-"
    last = (await db.execute(
        select(RentalRecord.rental_number).where(RentalRecord.rental_number.like(prefix + "%"))
        .order_by(RentalRecord.rental_number.desc()).limit(1))).scalar_one_or_none()
    n = int(last.rsplit("-", 1)[1]) + 1 if last else 1
    return f"{prefix}{n:04d}"


def _dec(v, default=None):
    try:
        return Decimal(str(v).replace(",", "").strip()) if str(v or "").strip() else default
    except (InvalidOperation, ValueError):
        return default


async def _get_rental(db, rental_id):
    try:
        rid = _uuid.UUID(str(rental_id))
    except ValueError:
        raise HTTPException(404, "Rental not found")
    r = (await db.execute(select(RentalRecord).where(RentalRecord.id == rid))).scalar_one_or_none()
    if not r:
        raise HTTPException(404, "Rental not found")
    return r


async def _move_stage(db, devices, to_stage, username, note, now):
    """Close each device's open StageMovement (exited_at) and log the new one —
    same bookkeeping as the other stage moves, batched in one query."""
    if not devices:
        return
    by_id = {d.id: d for d in devices}
    open_mvs = (await db.execute(
        select(StageMovement).where(StageMovement.device_id.in_(list(by_id)),
                                    StageMovement.exited_at.is_(None))
    )).scalars().all()
    for mv in open_mvs:
        d = by_id.get(mv.device_id)
        if d is not None and mv.to_stage == d.current_stage:
            mv.exited_at = now
    for d in devices:
        db.add(StageMovement(device_id=d.id, from_stage=d.current_stage, to_stage=to_stage,
                             moved_by=username, notes=note))
        d.current_stage = to_stage
        d.updated_at = now


# Rental / Returnable locations (2026-11-28, Pankaj): a tag On Rent sits at
# Location ID RENTAL or RETURNABLE (zone Rental / Returnable, floor space), created
# the first time it is needed. Back from rent -> the Showroom floor.
_SHORT_TERM_LOCATIONS = {"rental": ("RENTAL", "Rental — tags out on rent"),
                         "returnable": ("RETURNABLE", "Returnable — tags out on a Delivery Challan")}


async def _short_term_location(db, kind: str):
    from models.location import StorageLocation, UnitType, ZoneType
    unit_id, desc = _SHORT_TERM_LOCATIONS["returnable" if kind == "returnable" else "rental"]
    zone = ZoneType.returnable if kind == "returnable" else ZoneType.rental
    loc = (await db.execute(select(StorageLocation).where(StorageLocation.unit_id == unit_id))).scalar_one_or_none()
    if loc is None:
        loc = StorageLocation(zone=zone, unit_type=UnitType.floor, unit_id=unit_id,
                              description=desc, is_active=True)
        db.add(loc)
        await db.flush()
    elif loc.zone != zone:
        loc.zone = zone   # an earlier build made them in Dispatch Area
    return loc


async def _move_location(db, devices, loc, user, note):
    """Log a location move for each device (same bookkeeping as Transfers)."""
    from models.location import DeviceLocationLog, LocationAction
    if loc is None:
        return
    for d in devices:
        if d.location_id == loc.id:
            continue
        d.location_id = loc.id
        d.warehouse = loc.display_name
        d.bin_location = None   # a new Location ID resets the bin
        db.add(DeviceLocationLog(device_id=d.id, location_id=loc.id, action=LocationAction.moved,
                                 actor_id=user.id, actor_name=user.full_name or user.username, notes=note))


async def _back_to_showroom(db, devices, user, note):
    from models.location import StorageLocation
    from routers.pre_sale_iqc import _showroom_location_id
    sid = await _showroom_location_id(db)
    if sid and devices:
        await _move_location(db, devices, await db.get(StorageLocation, sid), user, note)


async def _undo_rental(db, devices, user, note, now) -> dict:
    """Cancel (2026-12-29, Pankaj): each tag goes back to the stage it was in
    before the rental. Ready to Sale tags go to the Showroom as before. Returns {stage label: count}."""
    from models.location import DeviceLocationLog, LocationAction, StorageLocation, ZoneType
    from services.repair_location import REPAIR_STAGES
    if not devices:
        return {}
    ids = [d.id for d in devices]
    came_from = {}
    for did, st in (await db.execute(
        select(StageMovement.device_id, StageMovement.from_stage)
        .where(StageMovement.device_id.in_(ids), StageMovement.to_stage == DeviceStage.on_rent)
        .order_by(StageMovement.moved_at))).all():
        came_from[did] = st                     # the latest move to On Rent wins
    groups = {}
    for d in devices:
        st = came_from.get(d.id)
        if st in (None, DeviceStage.on_rent, DeviceStage.sold):
            st = DeviceStage.ready_to_sale
        groups.setdefault(st, []).append(d)
    for st, ds in groups.items():
        await _move_stage(db, ds, st, user.username, note, now)
    await _back_to_showroom(db, groups.get(DeviceStage.ready_to_sale, []), user, note)
    # Repair stages: services/repair_location.py puts the tag on TRC Floor by
    # itself. Any other stage: back to its last location before the rental —
    # never the Showroom, which would turn it into Ready to Sale
    # (services/showroom_rule.py); no such location -> location cleared.
    others = [d for st, ds in groups.items()
              if st != DeviceStage.ready_to_sale and st not in REPAIR_STAGES for d in ds]
    if others:
        old = {}
        for did, loc in (await db.execute(
            select(DeviceLocationLog.device_id, StorageLocation)
            .join(StorageLocation, StorageLocation.id == DeviceLocationLog.location_id)
            .where(DeviceLocationLog.device_id.in_([d.id for d in others]),
                   StorageLocation.zone.notin_([ZoneType.rental, ZoneType.returnable, ZoneType.showroom]))
            .order_by(DeviceLocationLog.logged_at))).all():
            old[did] = loc
        for d in others:
            if d.id in old:
                await _move_location(db, [d], old[d.id], user, note)
            else:
                d.location_id = d.warehouse = d.bin_location = None
                db.add(DeviceLocationLog(device_id=d.id, location_id=None, action=LocationAction.moved, actor_id=user.id,
                                         actor_name=user.full_name or user.username, notes=note))
    from models.device import STAGE_LABELS
    return {STAGE_LABELS.get(st, STAGE_LABELS.get(st.value, st.value)): len(ds) for st, ds in groups.items()}


async def _items_of(db, rental_ids) -> dict:
    out: dict = {}
    if not rental_ids:
        return out
    for it in (await db.execute(
        select(RentalItem).where(RentalItem.rental_id.in_(list(rental_ids))).order_by(RentalItem.barcode)
    )).scalars().all():
        out.setdefault(it.rental_id, []).append(it)
    return out


# ── pages ────────────────────────────────────────────────────────────────────

# Rental Records tabs (2026-10-24): tab -> statuses shown. "returned" (old Mark
# Returned) counts as Complete.
# Active / Payment Due (2026-12-29, Pankaj): once the End Date passes, extra-day
# billing starts, so a rental still out moves from Active to Payment Due by
# itself (its stored status stays "active"; see _tab_cond). Extending the End
# Date brings it back to Active.
RENTAL_TABS = [("active", "Active", ("active",)), ("complete", "Complete", ("complete", "returned")),
               ("cancelled", "Cancelled", ("cancelled",)), ("payment_due", "Payment Due", ("payment_due",))]
# Returnables sub tabs (2026-11-28, Pankaj): Completed = returned; Cancelled =
# cancelled; Payment Due since 2026-12-29, same rule as Rentals.
RETURNABLE_TABS = [("active", "Active", ("active",)), ("complete", "Completed", ("complete", "returned")),
                   ("cancelled", "Cancelled", ("cancelled",)), ("payment_due", "Payment Due", ("payment_due",))]
RETURNABLE_DAYS = (5, 10, 15)


def _is_overdue(r) -> bool:
    return r.status == "active" and r.end_date < app_today()


def _tab_cond(tab: str, statuses):
    late = and_(RentalRecord.status == "active", RentalRecord.end_date < app_today())
    if tab == "payment_due":
        return or_(RentalRecord.status == "payment_due", late)
    if tab == "active":
        return and_(RentalRecord.status == "active", RentalRecord.end_date >= app_today())
    return RentalRecord.status.in_(statuses)


def _list_url(r, tab: str = "") -> str:
    """The list page on this record's own tab; ends ready for &success= / &error=."""
    tab = tab or ("payment_due" if r.status == "payment_due" or _is_overdue(r)
                  else {"returned": "complete"}.get(r.status, r.status))
    return f"/rentals?tab={tab}" + ("&kind=returnable" if r.rental_type == "returnable" else "")


def _accrued(r, out_count: int) -> Decimal:
    """Extra-day charge so far for the tags still out past the End Date."""
    if not out_count or r.status not in OPEN_STATUSES or r.end_date >= app_today():
        return Decimal("0")
    return _return_amounts(r, out_count, app_today())["outstanding"]


def _is_returnable():
    return RentalRecord.rental_type == "returnable"


@router.get("", response_class=HTMLResponse)
async def rental_records(request: Request, tab: str = Query(default="active"),
                         kind: str = Query(default="rental"),
                         od: str = Query(default=""),   # Overdue tile filter (2026-12-11): rental | returnable
                         db: AsyncSession = Depends(get_db), current_user: User = Depends(allowed)):
    # Rentals / Returnables pills (2026-11-28): NULL rental_type = rental.
    od = od if od in ("rental", "returnable") else ""
    if od:
        kind = od
    kind = "returnable" if kind == "returnable" else "rental"
    kind_cond = _is_returnable() if kind == "returnable" else or_(RentalRecord.rental_type.is_(None),
                                                                   RentalRecord.rental_type != "returnable")
    tab_list = RETURNABLE_TABS if kind == "returnable" else RENTAL_TABS
    tabs = {k: st for k, _l, st in tab_list}
    if tab not in tabs:
        tab = "active"
    today = app_today()
    overdue = RentalRecord.end_date < today
    tab_counts = {k: (await db.execute(select(func.count()).where(kind_cond, _tab_cond(k, st)))).scalar() or 0
                  for k, st in tabs.items()}
    kind_counts = {}
    for _k, _c in (("rental", or_(RentalRecord.rental_type.is_(None), RentalRecord.rental_type != "returnable")),
                   ("returnable", _is_returnable())):
        kind_counts[_k] = (await db.execute(select(func.count()).where(_c))).scalar() or 0
    # Summary tiles (2026-12-11, Pankaj), both kinds:
    #   Active  = status Active, return date not passed;
    #   Due     = the Payment Due tab: returned with money owed, or out past the
    #             return date (2026-12-29);
    #   Overdue = status Active, return date passed (part of Due).
    _rent_c = or_(RentalRecord.rental_type.is_(None), RentalRecord.rental_type != "returnable")
    _out = RentalRecord.status == "active"
    tiles = {}
    for _k, _c in (("rental", _rent_c), ("returnable", _is_returnable())):
        for _n, _w in (("active", and_(_out, ~overdue)), ("due", _tab_cond("payment_due", ())),
                       ("overdue", and_(_out, overdue))):
            tiles[f"{_k}_{_n}"] = (await db.execute(select(func.count()).where(_c, _w))).scalar() or 0
    q = (select(RentalRecord).where(kind_cond, _tab_cond(tab, tabs[tab]))
         .order_by(RentalRecord.created_at.desc()))
    if od:
        q = (select(RentalRecord).where(kind_cond, _out, overdue)
             .order_by(RentalRecord.end_date.asc()))
    rentals = (await db.execute(q)).scalars().all()
    items = await _items_of(db, [r.id for r in rentals])
    returns = await _returns_of(db, [r.id for r in rentals])
    returned_ids = await _returned_device_ids(db, [r.id for r in rentals])
    companies = await _companies_by_id(db, rentals)
    rows = []
    for r in rentals:
        its = items.get(r.id, [])
        rets = returns.get(r.id, [])
        due = [x for x in rets if x.decision in DUE_DECISIONS and x.paid_at is None]
        ent = _entity(r, companies.get(r.billing_company_id))
        summary = _model_summary([_item_dict(i) for i in its])
        out_count = len([i for i in its if i.device_id not in returned_ids.get(r.id, set())])
        accrued = _accrued(r, out_count)
        rows.append({"r": r, "accrued": accrued, "ent": ent, "duration": _duration_text(r), "models": summary,
                     "tags": [i.barcode for i in its],
                     "returns": rets, "due": due,
                     "due_total": sum((x.outstanding_amount for x in due), Decimal("0")),
                     "out_count": out_count,
                     "refs": list(dict.fromkeys(x.payment_reference for x in rets if x.payment_reference)),
                     "export": {
                         "Rental ID": r.rental_number,
                         **({"DC No.": r.delivery_challan or ""} if kind == "returnable" else {"Invoice No.": r.invoice_number or ""}),
                         "Created On": r.created_at.strftime("%d-%m-%Y") if r.created_at else "",
                         "Status": "Overdue" if _is_overdue(r) else dict(RENTAL_STATUSES).get(r.status, r.status),
                         "Bill Type": dict(BILL_TYPES).get(r.bill_type, r.bill_type),
                         "Billing Entity": ent["name"],
                         "Billing Entity GSTIN": ent["gstin"],
                         "Billing Entity Address": ent["address"],
                         "Billing Entity State": ent["state"],
                         "Billing Entity Phone": ent["phone"],
                         "Billing Entity Email": ent["email"],
                         "Company Name": r.customer_company or "",
                         "GSTIN": r.customer_gstin or "",
                         "Person Name": r.person_name or "",
                         "Phone": r.phone or "",
                         "Email": r.email or "",
                         "City": r.city or "",
                         "State": r.state or "",
                         "Address": r.address or "",
                         "Models": len(summary),
                         "Model List": "; ".join(_model_line(g) for g in summary),
                         "Tags": len(its),
                         "Tag Numbers": " ".join(i.barcode for i in its),
                         "Duration": _duration_text(r),
                         "Start Date": r.start_date.strftime("%d-%m-%Y"),
                         "End Date": r.end_date.strftime("%d-%m-%Y"),
                         "Quantity": r.total_quantity,
                         "Min Selling Total": str(r.suggested_price) if r.suggested_price is not None else "",
                         "Price": str(r.total_price),
                         "Notes": r.notes or "",
                         "Created By": r.created_by or "",
                         "Closed On": r.closed_at.strftime("%d-%m-%Y") if r.closed_at else "",
                         "Closed By": r.closed_by or "",
                         "Returns": " ".join(x.return_number for x in rets),
                         "Outstanding Due": str(sum((x.outstanding_amount for x in due), Decimal("0"))),
                         "Overdue Billing till Today": str(accrued),
                         "Invoice / UTR": "; ".join(dict.fromkeys(x.payment_reference for x in rets
                                                                  if x.payment_reference)),
                     }})
    return templates.TemplateResponse("rentals/list.html", {
        "request": request, "current_user": current_user, "rows": rows, "tab": tab,
        "tabs": tab_list, "tab_counts": tab_counts, "kind": kind, "kind_counts": kind_counts,
        "tiles": tiles, "od": od,
        "statuses": RENTAL_STATUSES, "status_labels": dict(RENTAL_STATUSES),
        "bill_types": dict(BILL_TYPES), "today": app_today(),
    })


@router.get("/new", response_class=HTMLResponse)
async def rental_new(request: Request, type: str = Query(default="rental"),
                     db: AsyncSession = Depends(get_db), current_user: User = Depends(allowed)):
    from utils.price_export import price_add_block   # a rental sets its price (2026-11-03)
    _blk = price_add_block(current_user, "rentals", "/rentals")
    if _blk is not None:
        return _blk
    companies = (await db.execute(
        select(Company).where(Company.is_active.isnot(False)).order_by(Company.company_name))).scalars().all()
    company_json = {str(c.id): {"name": c.company_name, "entity": c.company_entity or "",
                                "address": c.company_address or "", "gstin": c.company_gstin or "",
                                "state": c.company_state or "", "phone": c.company_phone or "",
                                "email": c.company_email or ""} for c in companies}
    return templates.TemplateResponse("rentals/form.html", {
        "request": request, "current_user": current_user, "companies": companies,
        "company_json": company_json, "units": DURATION_UNITS, "today": app_today().isoformat(),
        "rental_type": "returnable" if type == "returnable" else "rental",
        "dispatch_locations": await __import__("services.dispatch", fromlist=["active_locations"]).active_locations(db),
    })


@router.get("/tags/search")
async def rental_tag_search(q: str = Query(default=""), db: AsyncSession = Depends(get_db),
                            current_user: User = Depends(allowed)):
    if len(q.strip()) < 2:
        return JSONResponse(_blank_prices(current_user, 'rentals', {"tags": []}, ['min_price', 'device_price', 'price']))
    found = await _ready_tags(db, q=q, limit=50)
    return JSONResponse(_blank_prices(current_user, 'rentals', {"tags": [_tag_json(d, mp) for d, mp in found]}, ['min_price', 'device_price', 'price']))


@router.post("/tags/details")
async def rental_tag_details(barcodes: str = Form(""), db: AsyncSession = Depends(get_db),
                             current_user: User = Depends(allowed)):
    return JSONResponse(_blank_prices(current_user, 'rentals', await _lookup(db, barcodes.replace("\n", ",").split(",")), ['min_price', 'device_price', 'price']))


@router.post("/tags/upload")
async def rental_tag_upload(file: UploadFile = File(...), db: AsyncSession = Depends(get_db),
                            current_user: User = Depends(allowed)):
    """CSV / text of Tag Numbers — first column; a header row is skipped."""
    text = decode_csv_bytes(await file.read())
    barcodes = []
    for row in csv.reader(io.StringIO(text)):
        if not row:
            continue
        v = (row[0] or "").strip().lstrip("﻿")
        if not v or v.lower().replace(" ", "") in ("tag", "tagnumber", "tagno", "barcode", "tag_number"):
            continue
        barcodes.append(v)
    if not barcodes:
        return JSONResponse(_blank_prices(current_user, 'rentals', {"error": "No Tag Numbers found in the file (first column)."}, ['min_price', 'device_price', 'price']))
    return JSONResponse(_blank_prices(current_user, 'rentals', await _lookup(db, barcodes), ['min_price', 'device_price', 'price']))


@router.post("/new")
async def rental_create(
    request: Request,
    barcodes: str = Form(""),
    billing_company_id: str = Form(""),
    bill_type: str = Form(""),
    customer_company: str = Form(""), customer_gstin: str = Form(""),
    person_name: str = Form(""), phone: str = Form(""), email: str = Form(""),
    city: str = Form(""), state: str = Form(""), address: str = Form(""),
    duration_value: str = Form(""), duration_unit: str = Form("months"),
    start_date: str = Form(""),
    total_price: str = Form(""),
    notes: str = Form(""),
    rental_type: str = Form("rental"),
    delivery_challan: str = Form(""),
    invoice_number: str = Form(""),           # Finance's invoice no., Rentals (2026-12-29)
    dispatch_location_id: str = Form(""),     # Dispatch From (2026-12-10)
    ship_to_different: str = Form(""),        # Ship To (2026-12-10)
    ship_address: str = Form(""),
    ship_city: str = Form(""),
    ship_state: str = Form(""),
    db: AsyncSession = Depends(get_db), current_user: User = Depends(allowed),
):
    returnable = rental_type == "returnable"

    def back(msg):
        return RedirectResponse(url="/rentals/new?error=" + quote(msg)
                                + ("&type=returnable" if returnable else ""), status_code=302)

    # Billing entity (copied onto the record)
    try:
        company = (await db.execute(select(Company).where(Company.id == _uuid.UUID(billing_company_id)))).scalar_one_or_none()
    except ValueError:
        company = None
    if not company:
        return back("Select the Billing Entity.")
    if bill_type not in dict(BILL_TYPES):
        return back("Choose Billing To: Business or Individual.")
    if not person_name.strip():
        return back("Enter the customer's Person Name.")
    if bill_type == "business" and not customer_company.strip():
        return back("Enter the Company Name for a Business customer.")
    try:
        dur = int(duration_value)
    except ValueError:
        dur = 0
    if dur <= 0 or duration_unit not in _UNIT_LABELS:
        return back("Enter the Rental Duration (a number and a unit).")
    if returnable and (duration_unit != "days" or dur not in RETURNABLE_DAYS):
        return back("Returnable Duration must be 5, 10 or 15 days.")
    try:
        start = date.fromisoformat(start_date) if start_date else app_today()
    except ValueError:
        return back("Start Date is not a valid date.")

    # Tags: re-checked here — any stage except On Rent / Sold (2026-11-28).
    wanted = [b for b in barcodes.replace("\n", ",").split(",") if b.strip()]
    if not wanted:
        return back("Add at least one tag.")
    found = await _ready_tags(db, barcodes=wanted)
    found_keys = {d.barcode.upper() for d, _ in found}
    missing = sorted({b.strip() for b in wanted if b.strip().upper() not in found_keys})
    if missing:
        return back(f"Already On Rent / Sold (or not found): {', '.join(missing[:20])}"
                    + (f" and {len(missing) - 20} more" if len(missing) > 20 else ""))

    quantity = len(found)
    suggested = sum((mp for _d, mp in found if mp is not None), Decimal("0")).quantize(Decimal("0.01"))
    price = _dec(total_price, suggested)
    if price is None or price < 0:
        return back("Total Price must be a number (0 or more).")

    entity = dict(billing_company_id=company.id, billing_entity_name=company.company_name,
                  billing_entity_address=company.company_address, billing_entity_gstin=company.company_gstin,
                  billing_entity_state=company.company_state, billing_entity_phone=company.company_phone,
                  billing_entity_email=company.company_email)
    devices = [d for d, _ in found]
    prices = [mp for _, mp in found]
    device_ids = [d.id for d in devices]
    r = None
    from services.dispatch import dispatch_snapshot as _dsnap
    _dispatch = await _dsnap(db, dispatch_location_id)
    from services.ship_to import ship_fields as _shipf
    _ship = _shipf(ship_to_different, ship_address, ship_city, ship_state)   # Ship To (2026-12-10)
    for _attempt in range(3):
        r = RentalRecord(
            rental_number=await _next_rental_number(db, "returnable" if returnable else "rental"), status="active", **entity,
            bill_type=bill_type,
            customer_company=(customer_company.strip()[:200] or None) if bill_type == "business" else None,
            customer_gstin=(customer_gstin.strip().upper()[:20] or None) if bill_type == "business" else None,
            person_name=person_name.strip()[:150], phone=phone.strip()[:20] or None,
            email=email.strip()[:150] or None, city=city.strip()[:100] or None,
            state=state.strip()[:100] or None, address=address.strip() or None,
            duration_value=dur, duration_unit=duration_unit, start_date=start,
            end_date=_end_date(start, dur, duration_unit),
            total_quantity=quantity, suggested_price=suggested, total_price=price.quantize(Decimal("0.01")),
            notes=notes.strip() or None, created_by=current_user.username,
            rental_type="returnable" if returnable else "rental",
            delivery_challan=(delivery_challan.strip()[:50] or None) if returnable else None,
            invoice_number=None if returnable else (invoice_number.strip()[:50] or None),
            **_dispatch, **_ship,
        )
        db.add(r)
        try:
            await db.flush()
            break
        except IntegrityError:   # Rental ID taken by a parallel submit — retry with the next one
            await db.rollback()
            r = None
            devices = [await db.get(Device, i) for i in device_ids]   # reload after rollback
    if r is None:
        return back("Could not allocate a Rental ID — please submit again.")

    now = app_now()
    for d, mp in zip(devices, prices):
        db.add(RentalItem(
            rental_id=r.id, device_id=d.id, barcode=d.barcode, make=d.brand, model=d.model,
            cpu=d.cpu, generation=d.generation, ram=_ram(d) or None, storage=_storage(d) or None,
            grade=_grade(d) or None, min_selling_price=mp,
        ))
    await _move_stage(db, devices, DeviceStage.on_rent, current_user.username,
                      f"On Rent — {r.rental_number}", now)
    await _move_location(db, devices, await _short_term_location(db, r.rental_type), current_user,
                         f"{'Returnable' if returnable else 'Rental'} — {r.rental_number}")
    await audit(db, user=current_user, action="RENTAL_CREATED", table_name="rental_records",
                record_id=r.rental_number,
                new_value={"rental_number": r.rental_number, "billing_entity": r.billing_entity_name,
                           "bill_type": bill_type, "customer": r.customer_company or r.person_name,
                           "tags": quantity, "duration": f"{dur} {duration_unit}",
                           "start_date": start.isoformat(), "suggested_price": str(suggested),
                           "total_price": str(r.total_price),
                           "rental_type": r.rental_type,
                           **({"delivery_challan": r.delivery_challan} if r.delivery_challan else {}),
                           **({"invoice_number": r.invoice_number} if r.invoice_number else {})},
                request=request)
    await db.commit()
    return RedirectResponse(url=("/rentals?kind=returnable&success=" if returnable else "/rentals?success=") + quote(
        f"{'Returnable' if returnable else 'Rental'} {r.rental_number} created — {quantity} tag(s) moved to On Rent"),
        status_code=302)


# ── Rental Return (2026-10-24) ───────────────────────────────────────────────
# Returns > New > "Rental Return" tab. Scan the tags received back (all from one
# rental; some or all of its tags), pick the Received Date, then Payment Due
# (receipt; Mark Paid later with an Invoice / UTR number) or Waive Off. Amounts
# are worked out here, never taken from the page (financial-snapshot pattern).

OPEN_STATUSES = ("active", "payment_due")


async def _returned_device_ids(db, rental_ids) -> dict:
    """{rental_id: {device ids already received back in a Rental Return}}."""
    out: dict = {}
    if not rental_ids:
        return out
    for rid, did in (await db.execute(
        select(RentalReturn.rental_id, RentalReturnItem.device_id)
        .join(RentalReturnItem, RentalReturnItem.rental_return_id == RentalReturn.id)
        .where(RentalReturn.rental_id.in_(list(rental_ids)))
    )).all():
        out.setdefault(rid, set()).add(did)
    return out


async def _returns_of(db, rental_ids) -> dict:
    out: dict = {}
    if not rental_ids:
        return out
    for x in (await db.execute(
        select(RentalReturn).where(RentalReturn.rental_id.in_(list(rental_ids)))
        .order_by(RentalReturn.created_at)
    )).scalars().all():
        out.setdefault(x.rental_id, []).append(x)
    return out


def _return_amounts(r: RentalRecord, n_tags: int, received: date) -> dict:
    """Server-side amounts for returning n_tags of rental r on `received`."""
    days = max(1, (r.end_date - r.start_date).days + 1)
    qty = max(1, r.total_quantity or 1)
    per_tag = Decimal(r.total_price or 0) / qty
    daily = per_tag / days
    extra = max(0, (received - r.end_date).days)
    return {
        "rental_days": days,
        "daily_rate": daily.quantize(Decimal("0.0001")),
        "rental_price": (per_tag * n_tags).quantize(Decimal("0.01")),
        "extra_days": extra,
        "outstanding": (daily * extra * n_tags).quantize(Decimal("0.01")),
    }


async def _refresh_status(db, r: RentalRecord, username: str, now) -> None:
    """Rental status after a return / Mark Paid: Payment Due while any return
    is unpaid; otherwise Active while tags are still out, else Complete."""
    if r.status == "cancelled":
        return
    rets = (await _returns_of(db, [r.id])).get(r.id, [])
    unpaid = any(x.decision in DUE_DECISIONS and x.paid_at is None for x in rets)
    item_ids = {it.device_id for it in (await _items_of(db, [r.id])).get(r.id, [])}
    remaining = item_ids - (await _returned_device_ids(db, [r.id])).get(r.id, set())
    new = "payment_due" if unpaid else ("active" if remaining else "complete")
    r.status = new
    if not remaining and r.closed_at is None:
        r.closed_at = now
        r.closed_by = username


async def _next_return_number(db: AsyncSession) -> str:
    prefix = f"RRT-{app_today().year}-"
    last = (await db.execute(
        select(RentalReturn.return_number).where(RentalReturn.return_number.like(prefix + "%"))
        .order_by(RentalReturn.return_number.desc()).limit(1))).scalar_one_or_none()
    n = int(last.rsplit("-", 1)[1]) + 1 if last else 1
    return f"{prefix}{n:04d}"


def _rental_brief(r: RentalRecord) -> dict:
    return {
        "id": str(r.id), "number": r.rental_number, "status": r.status,
        "start_date": r.start_date.isoformat(), "stop_date": r.end_date.isoformat(),
        "start_text": r.start_date.strftime("%d-%m-%Y"), "stop_text": r.end_date.strftime("%d-%m-%Y"),
        "rental_days": max(1, (r.end_date - r.start_date).days + 1),
        "total_quantity": r.total_quantity, "total_price": str(r.total_price),
        "bill_type": dict(BILL_TYPES).get(r.bill_type, r.bill_type),
        "customer_company": r.customer_company or "", "customer_gstin": r.customer_gstin or "",
        "person_name": r.person_name or "", "phone": r.phone or "", "email": r.email or "",
        "city": r.city or "", "state": r.state or "", "address": r.address or "",
    }


async def _open_rental_of_tag(db, barcode: str):
    """(device, rental, error) for a tag out on an open rental and not yet returned."""
    bc = (barcode or "").strip()
    if not bc:
        return None, None, "Enter a Tag Number."
    # Every tag spelled this way (2026-12-03): the same Tag Number can exist
    # twice with a different letter case (e.g. ...L0904 and ...l0904); the
    # one on the open rental is the one to return, whichever comes first.
    devices = (await db.execute(select(Device).where(func.upper(Device.barcode) == bc.upper())
                                .order_by(Device.barcode == bc, Device.created_at))).scalars().all()
    if not devices:
        return None, None, f"{bc}: tag not found."
    rows = (await db.execute(
        select(RentalRecord, RentalItem.device_id).join(RentalItem, RentalItem.rental_id == RentalRecord.id)
        .where(RentalItem.device_id.in_([d.id for d in devices]), RentalRecord.status.in_(OPEN_STATUSES))
        .order_by(RentalRecord.created_at.desc())
    )).all()
    returned = await _returned_device_ids(db, list({r.id for r, _d in rows}))
    by_id = {d.id: d for d in devices}
    for r, did in rows:
        if did not in returned.get(r.id, set()):
            return by_id[did], r, None
    device = devices[-1]
    return device, None, f"{device.barcode}: not out on an open rental (or already returned)."


@router.get("/return/lookup")
async def rental_return_lookup(barcode: str = Query(default=""), db: AsyncSession = Depends(get_db),
                               current_user: User = Depends(allowed)):
    device, r, err = await _open_rental_of_tag(db, barcode)
    if err:
        return JSONResponse(_blank_prices(current_user, 'rentals', {"ok": False, "error": err}, ['total_price', 'price', 'daily_rate', 'rental_price']))
    return JSONResponse(_blank_prices(current_user, 'rentals', {"ok": True, "tag": {"barcode": device.barcode, "make": device.brand or "",
                                              "model": device.model or ""},
                         "rental": _rental_brief(r)}, ['total_price', 'price', 'daily_rate', 'rental_price']))


@router.get("/return/rental/{rental_id}")
async def rental_return_prefill(rental_id: str, db: AsyncSession = Depends(get_db),
                                current_user: User = Depends(allowed)):
    """The tags of one rental still out — the Rental Return tab opened from
    Rental Records' Return button starts with these."""
    r = await _get_rental(db, rental_id)
    if r.status not in OPEN_STATUSES:
        return JSONResponse(_blank_prices(current_user, 'rentals', {"ok": False, "error": f"{r.rental_number} is {r.status}."}, ['total_price', 'price', 'daily_rate', 'rental_price']))
    done = (await _returned_device_ids(db, [r.id])).get(r.id, set())
    tags = [{"barcode": it.barcode, "make": it.make or "", "model": it.model or ""}
            for it in (await _items_of(db, [r.id])).get(r.id, []) if it.device_id not in done]
    return JSONResponse(_blank_prices(current_user, 'rentals', {"ok": True, "rental": _rental_brief(r), "tags": tags}, ['total_price', 'price', 'daily_rate', 'rental_price']))


@router.post("/return/submit")
async def rental_return_submit(
    request: Request,
    barcodes: str = Form(""),
    received_date: str = Form(""),
    decision: str = Form(""),
    notes: str = Form(""),                   # "Complaint Description" on the form (2026-11-05)
    return_reason: str = Form(""),           # optional (2026-11-05)
    condition_on_return: str = Form(""),     # optional (2026-11-19)
    waiver_reason: str = Form(""),
    custom_price: str = Form(""),            # Custom Price decision (2026-11-19)
    db: AsyncSession = Depends(get_db), current_user: User = Depends(allowed),
):
    def back(msg):
        return RedirectResponse(url="/returns/new?active_tab=rental&error=" + quote(msg), status_code=302)

    if decision not in dict(RETURN_DECISIONS):
        return back("Choose Payment Due, Custom Price or Waive Off.")
    custom_amt = None
    if decision == "custom_price":
        try:
            custom_amt = Decimal((custom_price or "").replace(",", "").strip()).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            custom_amt = None
        if custom_amt is None or custom_amt <= 0:
            return back("Enter the Custom Price (more than ₹0), or choose Waive Off.")
    try:
        received = date.fromisoformat(received_date)
    except ValueError:
        return back("Pick the Received Date.")
    wanted, seen = [], set()
    for b in barcodes.replace("\n", ",").split(","):
        b = b.strip()
        if b and b.upper() not in seen:
            seen.add(b.upper())
            wanted.append(b)
    if not wanted:
        return back("Scan at least one Tag Number.")
    rental, devices, errors = None, [], []
    for b in wanted:
        device, r, err = await _open_rental_of_tag(db, b)
        if err:
            errors.append(err)
            continue
        if rental is None:
            rental = r
        elif r.id != rental.id:
            errors.append(f"{device.barcode} is on {r.rental_number}, not {rental.rental_number} — "
                          "return one rental at a time.")
            continue
        devices.append(device)
    if errors:
        return back(" ".join(errors[:5]) + (f" (+{len(errors) - 5} more)" if len(errors) > 5 else ""))
    if received < rental.start_date:
        return back("Received Date can't be before the Rental Start Date.")

    amt = _return_amounts(rental, len(devices), received)
    # Nothing owed: never Payment Due of Rs 0, close it as Waive Off (2026-12-29).
    if decision == "payment_due" and amt["outstanding"] <= 0:
        decision = "waive_off"
    now = app_now()
    ret = None
    for _attempt in range(3):
        ret = RentalReturn(
            return_number=await _next_return_number(db), rental_id=rental.id, received_date=received,
            stop_date=rental.end_date, rental_price=amt["rental_price"], daily_rate=amt["daily_rate"],
            extra_days=amt["extra_days"], decision=decision,
            # Custom Price: the typed amount is what's owed; the calculated
            # one stays in the audit row (calculated_outstanding).
            outstanding_amount=custom_amt if custom_amt is not None else amt["outstanding"],
            # optional reason when waived (2026-10-29, same as Customer / External returns)
            waiver_reason=(waiver_reason.strip() or None) if decision == "waive_off" else None,
            return_reason=(return_reason.strip()[:100] or None),
            condition_on_return=(condition_on_return.strip()[:50] or None),
            notes=notes.strip() or None, created_by=current_user.username)
        db.add(ret)
        try:
            await db.flush()
            break
        except IntegrityError:
            await db.rollback()
            ret = None
            rental = await db.get(RentalRecord, rental.id)
            devices = [await db.get(Device, d_id) for d_id in [d.id for d in devices]]
    if ret is None:
        return back("Could not allocate a Return number — please submit again.")
    for d in devices:
        db.add(RentalReturnItem(rental_return_id=ret.id, device_id=d.id, barcode=d.barcode))
    on_rent = [d for d in devices if d.current_stage == DeviceStage.on_rent]
    await _move_stage(db, on_rent, DeviceStage.ready_to_sale, current_user.username,
                      f"Rental Return {ret.return_number} — {rental.rental_number}", now)
    await _back_to_showroom(db, on_rent, current_user, f"Rental Return {ret.return_number} — {rental.rental_number}")
    await db.flush()
    await _refresh_status(db, rental, current_user.username, now)
    await audit(db, user=current_user, action="RENTAL_RETURN", table_name="rental_returns",
                record_id=ret.return_number,
                new_value={"rental": rental.rental_number, "tags": [d.barcode for d in devices],
                           "received_date": received.isoformat(), "stop_date": rental.end_date.isoformat(),
                           "rental_price": str(amt["rental_price"]), "daily_rate": str(amt["daily_rate"]),
                           "extra_days": amt["extra_days"], "outstanding": str(amt["outstanding"]),
                           "decision": decision, "rental_status": rental.status,
                           "calculated_outstanding": str(amt["outstanding"]),
                           "condition_on_return": ret.condition_on_return,
                           "custom_price": str(custom_amt) if custom_amt is not None else None,
                           "waiver_reason": ret.waiver_reason},
                request=request)
    await db.commit()
    msg = (f"{ret.return_number}: {len(devices)} tag(s) of {rental.rental_number} received back — "
           + ((f"₹{ret.outstanding_amount:,.2f} Payment Due" if _cvp_r(current_user, "rentals") else "Payment Due")
              + (" (Custom Price)" if decision == "custom_price" else "")
              if decision in DUE_DECISIONS else ("Waived Off" if amt["outstanding"] > 0 else "nothing due"))
           + (f". {rental.rental_number} is still Active (tags still out)." if rental.status == "active" else "."))
    return RedirectResponse(url=_list_url(rental) + "&success=" + quote(msg), status_code=302)


@router.get("/returns/{return_id}/receipt", response_class=HTMLResponse)
async def rental_return_receipt(request: Request, return_id: str, db: AsyncSession = Depends(get_db),
                                current_user: User = Depends(allowed)):
    """Payment Due receipt — printable (Print / Save as PDF)."""
    try:
        rid = _uuid.UUID(return_id)
    except ValueError:
        raise HTTPException(404, "Return not found")
    ret = (await db.execute(select(RentalReturn).where(RentalReturn.id == rid))).scalar_one_or_none()
    if not ret:
        raise HTTPException(404, "Return not found")
    r = await db.get(RentalRecord, ret.rental_id)
    items = (await db.execute(select(RentalReturnItem).where(RentalReturnItem.rental_return_id == ret.id)
                              .order_by(RentalReturnItem.barcode))).scalars().all()
    rent_items = {it.device_id: it for it in (await _items_of(db, [r.id])).get(r.id, [])}
    company = (await _companies_by_id(db, [r])).get(r.billing_company_id)
    return templates.TemplateResponse("rentals/return_receipt.html", {
        "request": request, "current_user": current_user, "ret": ret, "r": r,
        "lines": [{"barcode": i.barcode, "it": rent_items.get(i.device_id)} for i in items],
        "ent": _entity(r, company), "decisions": dict(RETURN_DECISIONS),
        "rental_days": max(1, (r.end_date - r.start_date).days + 1),
    })


@router.post("/{rental_id}/paid")
async def rental_mark_paid(request: Request, rental_id: str, payment_reference: str = Form(""),
                           db: AsyncSession = Depends(get_db), current_user: User = Depends(allowed)):
    """Mark Paid: every unpaid Payment Due return of this rental gets the
    Invoice / UTR number; the rental then moves on (Complete, or Active while
    tags are still out)."""
    r = await _get_rental(db, rental_id)
    ref = payment_reference.strip()[:100]
    if not ref:
        return RedirectResponse(url=_list_url(r) + "&error=" + quote("Enter the Invoice or UTR number."),
                                status_code=302)
    unpaid = [x for x in (await _returns_of(db, [r.id])).get(r.id, [])
              if x.decision in DUE_DECISIONS and x.paid_at is None]
    if not unpaid:
        return RedirectResponse(url=_list_url(r) + "&error=" + quote(f"{r.rental_number} has nothing due."),
                                status_code=302)
    now = app_now()
    for x in unpaid:
        x.paid_at = now
        x.paid_by = current_user.username
        x.payment_reference = ref
    await db.flush()
    await _refresh_status(db, r, current_user.username, now)
    await audit(db, user=current_user, action="RENTAL_PAYMENT_RECEIVED", table_name="rental_returns",
                record_id=r.rental_number, old_value={"status": "payment_due"},
                new_value={"returns": [x.return_number for x in unpaid], "payment_reference": ref,
                           "amount": str(sum((x.outstanding_amount for x in unpaid), Decimal("0"))),
                           "rental_status": r.status},
                request=request)
    await db.commit()
    return RedirectResponse(url=_list_url(r) + "&success=" + quote(
        f"{r.rental_number} marked paid ({ref}) — now {dict(RENTAL_STATUSES).get(r.status, r.status)}."),
        status_code=302)


@router.post("/{rental_id}/extend")
async def rental_extend(request: Request, rental_id: str, new_end_date: str = Form(""),
                        notes: str = Form(""), db: AsyncSession = Depends(get_db),
                        current_user: User = Depends(allowed)):
    """Extend the return date of an overdue rental / returnable (2026-12-11,
    Pankaj): the Overdue badge's button. New End Date (today or later), the
    Duration recounted in days from the Start Date, a note added to the
    record's Notes (dated, with who extended it). The price is not changed."""
    r = await _get_rental(db, rental_id)
    back = "/rentals?kind=returnable" if (r.rental_type or "") == "returnable" else "/rentals?kind=rental"
    if r.status != "active":
        return RedirectResponse(url=back + "&error=" + quote(f"{r.rental_number} is not Active."), status_code=302)
    try:
        new_end = date.fromisoformat((new_end_date or "").strip())
    except ValueError:
        return RedirectResponse(url=back + "&error=" + quote("Pick the new return date."), status_code=302)
    today = app_today()
    if new_end < today or new_end <= r.start_date:
        return RedirectResponse(url=back + "&error=" + quote("The new return date must be today or later."),
                                status_code=302)
    old = {"end_date": str(r.end_date), "duration": _duration_text(r)}
    r.end_date = new_end
    r.duration_value = (new_end - r.start_date).days
    r.duration_unit = "days"
    who = (current_user.full_name or current_user.username or "").strip()
    note = (notes or "").strip()[:1000]
    line = (f"[{today.strftime('%d-%m-%Y')}] Return date extended from "
            f"{date.fromisoformat(old['end_date']).strftime('%d-%m-%Y')} to {new_end.strftime('%d-%m-%Y')} by {who}"
            + (f": {note}" if note else ""))
    r.notes = ((r.notes or "").rstrip() + "\n" + line).strip()
    await audit(db, user=current_user, action="RENTAL_EXTENDED", table_name="rental_records",
                record_id=r.rental_number, old_value=old,
                new_value={"end_date": str(new_end), "duration": _duration_text(r), "note": note},
                request=request)
    await db.commit()
    return RedirectResponse(url=back + "&success=" + quote(
        f"{r.rental_number}: return date extended to {new_end.strftime('%d-%m-%Y')}."), status_code=302)


@router.post("/{rental_id}/doc-number")
async def rental_doc_number(request: Request, rental_id: str, number: str = Form(""),
                            db: AsyncSession = Depends(get_db), current_user: User = Depends(allowed)):
    """Add / correct the number after the record is made (2026-12-29, Pankaj):
    a Rental's Invoice Number (from Finance) or a Returnable's DC number."""
    r = await _get_rental(db, rental_id)
    returnable = r.rental_type == "returnable"
    field, label = ("delivery_challan", "DC number") if returnable else ("invoice_number", "Invoice number")
    url = f"/rentals/{r.id}"
    if r.status == "cancelled":
        return RedirectResponse(url=f"{url}?error=" + quote(f"{r.rental_number} is cancelled."), status_code=302)
    old, new = getattr(r, field), " ".join(number.split())[:50] or None
    if new != old:
        setattr(r, field, new)
        await audit(db, user=current_user, action="RENTAL_DOC_NUMBER_CHANGED", table_name="rental_records",
                    record_id=r.rental_number, old_value={field: old}, new_value={field: new}, request=request)
        await db.commit()
    return RedirectResponse(url=f"{url}?success=" + quote(f"{label} {'saved' if new else 'removed'}"), status_code=302)


@router.get("/{rental_id}", response_class=HTMLResponse)
async def rental_view(request: Request, rental_id: str, db: AsyncSession = Depends(get_db),
                      current_user: User = Depends(allowed)):
    r = await _get_rental(db, rental_id)
    its = (await _items_of(db, [r.id])).get(r.id, [])
    company = (await _companies_by_id(db, [r])).get(r.billing_company_id)
    return templates.TemplateResponse("rentals/detail.html", {
        "request": request, "current_user": current_user, "r": r, "items": its, "overdue": _is_overdue(r),
        "ent": _entity(r, company), "can_convert": _can_convert(r),
        "summary": _model_summary([_item_dict(i) for i in its]), "duration": _duration_text(r),
        "bill_types": dict(BILL_TYPES), "statuses": dict(RENTAL_STATUSES),
    })


@router.get("/{rental_id}/print", response_class=HTMLResponse)
async def rental_print(request: Request, rental_id: str, db: AsyncSession = Depends(get_db),
                       current_user: User = Depends(allowed)):
    """Printable Rental Invoice (Rental) / Returnable Summary — Print / Save as PDF."""
    # Pricing View (2026-11-03): this page is all amounts — not shown without it.
    from utils.price_export import price_view_block as _pvb
    _pvblk = _pvb(current_user, "rentals", "/rentals")
    if _pvblk is not None:
        return _pvblk
    _blk = _price_block(current_user, 'rentals', f"/rentals/{rental_id}")   # Pricing Export (2026-11-03)
    if _blk is not None:
        return _blk
    r = await _get_rental(db, rental_id)
    its = (await _items_of(db, [r.id])).get(r.id, [])
    company = (await _companies_by_id(db, [r])).get(r.billing_company_id)
    ent = _entity(r, company)
    # GST on the receipt (2026-11-28, Pankaj): the Total Rental Price is GST-
    # inclusive, split the same way as a sale's Tax Invoice — Billing From
    # state = Billing To state → CGST + SGST, else IGST. No customer state →
    # treated as the same state.
    # Rentals only — a Returnable carries no GST (its document is the Delivery Challan).
    gst = None
    if r.rental_type != "returnable":
        from routers.invoices import _compute_gst, _fetch_gst_rates
        _intra, _inter = await _fetch_gst_rates(db)
        gst = _compute_gst(float(r.total_price or 0), ent["state"] or "",
                           (r.state or "").strip() or (ent["state"] or ""),
                           intra_rate=_intra, inter_rate=_inter)
    # Rental Invoice (2026-12-10, Pankaj): replaces the Rental Summary — same
    # layout as the sale Tax Invoice: one row per tag, its share of the taxable
    # value (split evenly, the paisa left over on the last row), Qty 1.
    inv_lines = []
    if r.rental_type != "returnable" and its:
        from decimal import Decimal, ROUND_HALF_UP
        from models.device import Device as _Dev
        _sn = dict((await db.execute(select(_Dev.id, _Dev.serial_no).where(
            _Dev.id.in_([i.device_id for i in its if i.device_id])))).all())
        _taxable = Decimal(str(gst["taxable"] if gst else float(r.total_price or 0)))
        _each = (_taxable / len(its)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        for n, i in enumerate(its):
            amt = _each if n < len(its) - 1 else _taxable - _each * (len(its) - 1)
            inv_lines.append({"make": i.make or "", "model": i.model or "",
                              "specs": " · ".join(x for x in [i.cpu, i.generation, i.ram, i.storage] if x),
                              "tag": i.barcode, "sn": _sn.get(i.device_id) or "", "grade": i.grade or "",
                              "amount": float(amt)})
    # Per-line GST columns + totals row (2026-12-10, Pankaj).
    from utils.tax_lines import split_tax
    _tx, _inv_tax_totals = split_tax([l["amount"] for l in inv_lines], gst)
    for _l, _r in zip(inv_lines, _tx):
        _l["tax"] = _r
    return templates.TemplateResponse("rentals/print.html", {
        "request": request, "current_user": current_user, "r": r, "items": its,
        "ent": ent, "gst": gst, "brand": await _rental_brand(db, r, company), "inv_lines": inv_lines,
        "inv_tax_totals": _inv_tax_totals,
        "policy": await __import__("routers.terms_conditions", fromlist=["x"]).doc_policy(
            db, "returnable_summary" if r.rental_type == "returnable" else "rental_invoice"),
        "period": __import__("utils.doc_period", fromlist=["x"]).rental_period(r, _duration_text(r)),
        "summary": _model_summary([_item_dict(i) for i in its]), "duration": _duration_text(r),
        "bill_types": dict(BILL_TYPES), "statuses": dict(RENTAL_STATUSES),
    })


@router.get("/{rental_id}/challan", response_class=HTMLResponse)
async def rental_challan(request: Request, rental_id: str, db: AsyncSession = Depends(get_db),
                         current_user: User = Depends(allowed)):
    """Delivery Challan for a Returnable (2026-11-28, Pankaj) — items and
    quantities, no prices / GST. Browser Print / Save as PDF."""
    _blk = _price_block(current_user, 'rentals', f"/rentals/{rental_id}")   # same Download gate as Summary
    if _blk is not None:
        return _blk
    r = await _get_rental(db, rental_id)
    its = (await _items_of(db, [r.id])).get(r.id, [])
    company = (await _companies_by_id(db, [r])).get(r.billing_company_id)
    return templates.TemplateResponse("rentals/print.html", {
        "request": request, "current_user": current_user, "r": r, "items": its,
        "ent": _entity(r, company), "gst": None, "challan": True, "brand": await _rental_brand(db, r, company),
        "policy": await __import__("routers.terms_conditions", fromlist=["x"]).doc_policy(
            db, "returnable_challan" if r.rental_type == "returnable" else "rental_challan"),
        "summary": _model_summary([_item_dict(i) for i in its]), "duration": _duration_text(r),
        "bill_types": dict(BILL_TYPES), "statuses": dict(RENTAL_STATUSES),
    })


@router.get("/{rental_id}/summary")
async def rental_summary_json(rental_id: str, db: AsyncSession = Depends(get_db),
                              current_user: User = Depends(allowed)):
    """Rental Records' Quantity modal (2026-10-24): the detail page's Tags and
    Model Summary tables as JSON."""
    r = await _get_rental(db, rental_id)
    its = (await _items_of(db, [r.id])).get(r.id, [])
    return JSONResponse(_blank_prices(current_user, 'rentals', {
        "number": r.rental_number,
        "tags": [{"barcode": it.barcode, "make": it.make or "", "model": it.model or "", "cpu": it.cpu or "",
                  "gen": it.generation or "", "ram": it.ram or "", "storage": it.storage or "",
                  "grade": it.grade or "",
                  "min_price": float(it.min_selling_price) if it.min_selling_price is not None else None}
                 for it in its],
        "models": [{"make": g["make"], "model": g["model"], "cpu": g["cpu"], "gen": g["gen"], "ram": g["ram"],
                    "storage": g["storage"], "qty": g["qty"], "grades": g["grades"]}
                   for g in _model_summary([_item_dict(i) for i in its])],
    }, ['min_price', 'max_price', 'price', 'device_price', 'min_total', 'rental_price']))


@router.get("/{rental_id}/tags.csv")
async def rental_tags_csv(rental_id: str, db: AsyncSession = Depends(get_db),
                          current_user: User = Depends(allowed)):
    """The rental's tags in the All Inventory export format."""
    from routers.devices import _export_rows
    r = await _get_rental(db, rental_id)
    ids = [it.device_id for it in (await _items_of(db, [r.id])).get(r.id, [])]
    rows = []
    for i in range(0, len(ids), 20000):
        rows += (await db.execute(
            select(Device, Lot.lot_number).outerjoin(Lot, Device.lot_id == Lot.id)
            .where(Device.id.in_(ids[i:i + 20000])).order_by(Device.barcode))).all()
    from utils.price_export import can_export_prices
    resp = await _export_rows(db, rows, hide=() if can_export_prices(current_user, "rentals") else ["Device Price"])   # Pricing Export (2026-11-03)
    resp.headers["Content-Disposition"] = f"attachment; filename={r.rental_number}_tags.xlsx"   # Excel since 2026-11-18
    return resp


async def _close(request, rental_id, new_status, db, current_user):
    r = await _get_rental(db, rental_id)
    if r.status != "active":
        return RedirectResponse(url="/rentals?error=" + quote(f"{r.rental_number} is already {r.status}."),
                                status_code=302)
    ids = [it.device_id for it in (await _items_of(db, [r.id])).get(r.id, [])]
    devices = (await db.execute(select(Device).where(Device.id.in_(ids)))).scalars().all() if ids else []
    now = app_now()
    label = "Returned" if new_status == "returned" else "Cancelled"
    on_rent = [d for d in devices if d.current_stage == DeviceStage.on_rent]   # others moved on since — left untouched
    note = f"Rental {label} — {r.rental_number}"
    if new_status == "cancelled":
        went = await _undo_rental(db, on_rent, current_user, note, now)
    else:
        await _move_stage(db, on_rent, DeviceStage.ready_to_sale, current_user.username, note, now)
        await _back_to_showroom(db, on_rent, current_user, note)
        went = {"Ready to Sale": len(on_rent)}
    r.status = new_status
    r.closed_at = now
    r.closed_by = current_user.username
    await audit(db, user=current_user, action=f"RENTAL_{new_status.upper()}", table_name="rental_records",
                record_id=r.rental_number,
                old_value={"status": "active"},
                new_value={"status": new_status, "tags_back_to": went}, request=request)
    await db.commit()
    where = ", ".join(f"{n} tag(s) back to {s}" for s, n in went.items()) or "no tags to move"
    return RedirectResponse(url=_list_url(r) + "&success="
                            + quote(f"Rental {r.rental_number} {label.lower()} — {where}"),
                            status_code=302)


@router.post("/{rental_id}/return")
async def rental_return(request: Request, rental_id: str, db: AsyncSession = Depends(get_db),
                        current_user: User = Depends(allowed)):
    return await _close(request, rental_id, "returned", db, current_user)


# One-time fix (2026-12-01, Pankaj): these were recorded as Rentals before
# Returnables existed. Only they can be converted — once converted they are
# Returnables and the button is gone for good.
CONVERTIBLE_TO_RETURNABLE = {"RNT-2026-0002", "RNT-2026-0003", "RNT-2026-0004"}


def _can_convert(r) -> bool:
    return r.rental_type != "returnable" and r.rental_number in CONVERTIBLE_TO_RETURNABLE


@router.post("/{rental_id}/convert-to-returnable")
async def rental_convert_to_returnable(request: Request, rental_id: str, db: AsyncSession = Depends(get_db),
                                       current_user: User = Depends(allowed)):
    """Admin only (2026-12-01, Pankaj): a record made as a Rental before
    Returnables existed becomes a Returnable — new RTB- number, moved to the
    Returnables tab, tags still out move from Location RENTAL to RETURNABLE.
    Duration, dates, price, customer and tags stay as they are."""
    if getattr(current_user.role, "value", current_user.role) != "admin":
        raise HTTPException(403, "Only an admin can convert a rental")
    r = await _get_rental(db, rental_id)
    if not _can_convert(r):
        return RedirectResponse(url=f"/rentals/{r.id}?error=" + quote(f"{r.rental_number} can't be converted to a Returnable"),
                                status_code=302)
    old = r.rental_number
    for _attempt in range(3):
        r.rental_number = await _next_rental_number(db, "returnable")
        r.rental_type = "returnable"
        try:
            await db.flush()
            break
        except IntegrityError:
            await db.rollback()
            r = await _get_rental(db, rental_id)
    else:
        return RedirectResponse(url=f"/rentals/{rental_id}?error=" + quote("Could not allocate a Returnable ID — try again"),
                                status_code=302)
    its = (await _items_of(db, [r.id])).get(r.id, [])
    ids = [it.device_id for it in its]
    devices = (await db.execute(select(Device).where(Device.id.in_(ids)))).scalars().all() if ids else []
    out = [d for d in devices if d.current_stage == DeviceStage.on_rent] if r.status in ("active", "payment_due") else []
    await _move_location(db, out, await _short_term_location(db, "returnable"), current_user,
                         f"Returnable — {r.rental_number} (was Rental {old})")
    await audit(db, user=current_user, action="RENTAL_CONVERTED_TO_RETURNABLE", table_name="rental_records",
                record_id=r.rental_number, old_value={"rental_number": old, "rental_type": "rental"},
                new_value={"rental_number": r.rental_number, "rental_type": "returnable",
                           "tags_moved_to_returnable_location": len(out)}, request=request)
    await db.commit()
    return RedirectResponse(url=f"/rentals/{r.id}?success=" + quote(
        f"{old} is now Returnable {r.rental_number} — {len(out)} tag(s) moved to Location RETURNABLE"), status_code=302)


@router.post("/{rental_id}/cancel")
async def rental_cancel(request: Request, rental_id: str, db: AsyncSession = Depends(get_db),
                        current_user: User = Depends(allowed)):
    return await _close(request, rental_id, "cancelled", db, current_user)


@router.post("/{rental_id}/delete")
async def rental_delete(request: Request, rental_id: str, db: AsyncSession = Depends(get_db),
                        current_user: User = Depends(can_delete)):
    """Permanently delete a rental and its tag lines. Tags still On Rent from
    it go back to Ready to Sale first. The full record is written to the audit
    log before the delete (it is gone after the commit)."""
    r = await _get_rental(db, rental_id)
    its = (await _items_of(db, [r.id])).get(r.id, [])
    ids = [it.device_id for it in its]
    devices = (await db.execute(select(Device).where(Device.id.in_(ids)))).scalars().all() if ids else []
    on_rent = ([d for d in devices if d.current_stage == DeviceStage.on_rent]
               if r.status in ("active", "payment_due") else [])
    now = app_now()
    await _move_stage(db, on_rent, DeviceStage.ready_to_sale, current_user.username,
                      f"Rental Deleted — {r.rental_number}", now)
    await _back_to_showroom(db, on_rent, current_user, f"Rental Deleted — {r.rental_number}")
    snapshot = {c.name: (str(getattr(r, c.name)) if getattr(r, c.name) is not None else None)
                for c in RentalRecord.__table__.columns}
    snapshot["tags"] = [it.barcode for it in its]
    rets = (await db.execute(select(RentalReturn).where(RentalReturn.rental_id == r.id))).scalars().all()
    if rets:
        snapshot["returns"] = [{"return_number": x.return_number, "received_date": str(x.received_date),
                                "outstanding": str(x.outstanding_amount), "decision": x.decision,
                                "payment_reference": x.payment_reference} for x in rets]
    await audit(db, user=current_user, action="RENTAL_DELETED", table_name="rental_records",
                record_id=r.rental_number, old_value=snapshot,
                new_value={"deleted": True, "tags_back_to_ready_to_sale": len(on_rent)}, request=request)
    number = r.rental_number
    if rets:
        for ri in (await db.execute(select(RentalReturnItem).where(
                RentalReturnItem.rental_return_id.in_([x.id for x in rets])))).scalars().all():
            await db.delete(ri)
        await db.flush()
        for x in rets:
            await db.delete(x)
        await db.flush()
    for it in its:
        await db.delete(it)
    await db.flush()
    await db.delete(r)
    await db.commit()
    msg = f"Rental {number} deleted"
    if on_rent:
        msg += f" — {len(on_rent)} tag(s) back to Ready to Sale"
    return RedirectResponse(url="/rentals?success=" + quote(msg), status_code=302)
