"""
Sales Router — sale block enforcement + return re-entry to IQC + audit
"""
import logging
from templates_config import templates
from urllib.parse import quote, quote_plus
from utils.price_export import strip_price_columns as _strip_prices   # Pricing Export (2026-11-03)
import uuid as _uuid
import os
import re
import shutil
import time
from datetime import datetime, timedelta
from pathlib import Path
from utils.timezone import app_now, app_today
from decimal import Decimal
from fastapi import APIRouter, Depends, Form, File, Request, HTTPException, Query, BackgroundTasks, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession
import csv
import io
from sqlalchemy import select, func, text, or_, update, case, true
from utils.stage_page_filters import live_tag_filters
from fastapi.responses import StreamingResponse

from database import get_db
from utils.csv_decode import decode_csv_bytes
from models.user import User, UserRole
from models.device import Device, DeviceStage, DeviceGrade, StageMovement, STAGE_LABELS
from models.lot import Lot
from models.location import StorageLocation
from models.as_is_lot_price import AsIsLotPrice
from models.sales import Sale, Return, CN_STAGES, CN_STAGE_ACTION_LABELS
from models.company import Company
from models.crm import CRMSalesOpportunity, CRMContact
from models.dispatch_request import TelecallerDispatchRequest
from models.block_tags import BlockRecord, BlockRecordItem, BlockItemStatus, SOLD_NOTE_PREFIX
from auth.dependencies import get_current_user, require_roles, verify_csrf, require_module_perm
from services.control_engine import validate_sale_allowed
from services.cost_engine import (
    check_below_cost_warning, get_or_create_costings, below_cost_warning_for,
)
from services.audit_engine import audit
from utils.device_spec import gb_text_spaced, storage_display
from services.parts_changed import parts_badge_map, parts_display_map, spec_cell
from services.ready_pricing import (
    load_ready_rates, unit_price, tag_min_price, lot_price, as_is_min_price,
)
from services.event_bus import EventType, publish
from utils.touch_type import touch_badge_html
from utils.flag import flag_badge_html
from services.location_defaults import ensure_stage_location
from utils.warranty import (
    warranty_from_sold_at, latest_sold_at_map,
    parse_warranty_duration, warranty_status_for_sale,
)
from services.work_order_close import wo_open  # open = not completed / reassigned


# Model Summary "Total Quantity" grade split: (stored grade, label, badge class).
# Colours follow the Grade column of the Ready for Sale Tags table. Scrap is
# left out by request (2026-10-13): such tags still count in the Total.
_SUMMARY_GRADES = (
    ("A", "A", "bg-success"),
    ("B", "B", "bg-warning text-dark"),
    ("C", "C", "bg-danger"),
    ("D", "D", "bg-danger"),
    ("E", "E", "bg-info text-dark"),
    ("", "NG", "bg-light text-dark border"),   # NG = no grade set
)

router = APIRouter(tags=["sales"], dependencies=[Depends(verify_csrf)])

async def _remember_grn_stock(db, device_ids):
    """Before a tag's Invoice Number is overwritten, keep it counted under the
    GRN its current invoice belongs to (GRN Stocked is add-only). In a
    savepoint, so a failure here can never block the sale / edit itself."""
    try:
        from services.grn_stocked import remember_tags
        async with db.begin_nested():
            await remember_tags(db, list(device_ids))
    except Exception as e:  # noqa: BLE001
        logging.getLogger(__name__).warning(f"  [GRNStocked] could not remember tags: {e}")
allowed = require_roles(UserRole.admin, UserRole.sales, UserRole.sales_manager, UserRole.telecaller)
# Opened to every role (2026-09-03) — was require_roles(admin, sales,
# sales_manager, telecaller), same as `allowed` above. Reused by the page
# view itself, Multi-Request, Multi-Sell, and Upload Tags alike, so any
# narrower gate on just one of those (e.g. Upload Tags) would be a no-op —
# a user outside the old role set couldn't reach the page to use it anyway.
ready_allowed = get_current_user


async def ensure_sale_number_seq(db: AsyncSession) -> None:
    """Create sale_number_seq if this database never got it (2026-10-17).

    It is made by a one-off script (migrate_fix_prod_sale_seq.py), not by the
    schema auto-provisioner, so a database that missed that script 500'd on
    /sales/new. Checked with to_regclass (no failing statement, so no rollback
    of the caller's transaction), and seeded past the highest existing
    SALE-#### so a recreated sequence can't re-issue a number in use.
    Same idea as routers/part_sales.py's part_sale_number_seq self-heal."""
    exists = (await db.execute(text("SELECT to_regclass('sale_number_seq')"))).scalar()
    if exists:
        return
    highest = (await db.execute(text(
        "SELECT COALESCE(MAX(NULLIF(regexp_replace(sale_number, '\\D', '', 'g'), '')::bigint), 0) FROM sales"
    ))).scalar() or 0
    await db.execute(text(
        "CREATE SEQUENCE IF NOT EXISTS sale_number_seq START WITH %d" % (int(highest) + 1)))


async def _next_sale_number(db: AsyncSession) -> str:
    await ensure_sale_number_seq(db)
    result = await db.execute(text("SELECT nextval('sale_number_seq')"))
    seq = result.scalar()
    return f"SALE-{seq:04d}"


async def _profile_entity(db, user) -> str:
    """The user's profile entities (Primary + Additional, 2026-11-17) spelled
    as the Entity filter's options (capitals / spaces ignored), comma-joined;
    "" when none is set or matches an option."""
    from utils.master_data import entity_values
    key = lambda v: "".join((v or "").lower().split())  # noqa: E731
    mine = {key(e) for e in _user_entities(user)}
    if not mine:
        return ""
    return ",".join(e for e in await entity_values(db) if key(e) in mine)


def _user_entities(user) -> list:
    """Primary + Additional Entities of a user (models.user.User.all_entities)."""
    ents = getattr(user, "all_entities", None)
    if ents is None:
        ents = [getattr(user, "entity", None) or ""]
    return [e for e in ents if (e or "").strip()]


def _entity_values(raw: str) -> list:
    """Entity multi-select posts one comma-separated value (see
    templates/_multiselect_filter.html); entity names never contain a comma."""
    return [v.strip() for v in (raw or "").split(",") if v.strip()]



def _touch_clause(touch: str):
    """Touch Type filter for the Ready to Sale tables: "touch" = only tags Final
    QC marked Touch; "non_touch" = everything else (blank shows as NT)."""
    t = (touch or "").strip().lower()
    if t == "touch":
        return Device.touch_type == "touch"
    if t == "non_touch":
        return or_(Device.touch_type.is_(None), Device.touch_type != "touch")
    return None


def _device_type_of(device) -> str:
    """Device Type as these tables show it: device_type, else sub_category
    (blank on many records, sub_category means the same thing)."""
    return (device.device_type or "").strip() or (device.sub_category or "").strip()


_device_type_expr = func.coalesce(func.nullif(func.trim(Device.device_type), ""), Device.sub_category)


def _is_held(device) -> bool:
    """Ready to Sale's Blocked state (2026-10-22): a Block Tags hold
    (Device.is_blocked) OR assigned to a user (Device.assigned_to_user_id —
    Floor Movement / Assign / Block For). Open = neither."""
    return bool(device.is_blocked) or device.assigned_to_user_id is not None


def _avail_clause(availability: str):
    """Ready to Sale "Availability" filter (2026-10-22). Same rule as _is_held.
    None = no filter."""
    a = (availability or "").strip().lower()
    held = or_(Device.is_blocked.is_(True), Device.assigned_to_user_id.isnot(None))
    if a == "open":
        return ~held
    if a == "blocked":
        return held
    return None


def _avail_passes(device, availability: str) -> bool:
    a = (availability or "").strip().lower()
    if a == "open":
        return not _is_held(device)
    if a == "blocked":
        return _is_held(device)
    return True


def location_zone_options() -> list:
    """Ready for Sale Location filter (2026-11-13): zone names + No Location."""
    from models.location import ZONE_PICK_LABELS   # retired zones left out (2026-11-28)
    return list(ZONE_PICK_LABELS.values()) + ["No Location"]


def _location_clause(location: str):
    """Tags whose Location ID sits in one of the picked zones ("No Location"
    = no Location ID). None = no filter."""
    from models.location import ZONE_LABELS
    picked = set(_entity_values(location))
    if not picked:
        return None
    zones = [z for z, label in ZONE_LABELS.items() if label in picked]
    conds = []
    if zones:
        conds.append(Device.location_id.in_(select(StorageLocation.id).where(StorageLocation.zone.in_(zones))))
    if "No Location" in picked:
        conds.append(Device.location_id.is_(None))
    return or_(*conds) if conds else Device.id.is_(None)


def _row_passes(device, touch: str, entities: list, dtypes: list | None = None) -> bool:
    """Same Touch Type + Entity filter as _touch_clause, applied in Python to the
    already-loaded rows behind the Model Summary / As-Is Lot tables."""
    t = (touch or "").strip().lower()
    is_touch = (device.touch_type or "").strip().lower() == "touch"
    if t == "touch" and not is_touch:
        return False
    if t == "non_touch" and is_touch:
        return False
    if entities and (device.entity or "") not in entities:
        return False
    if dtypes and _device_type_of(device) not in dtypes:
        return False
    return True

def _grade_clause(grade: str):
    """Grades filter for the Ready for Sale Tags table (2026-10-27): same
    values as the Model Summary's (A..E, scrap, "NG" = no grade). None = no
    filter."""
    vals = _entity_values(grade)
    if not vals:
        return None
    codes = [DeviceGrade(v) for v in vals if v in DeviceGrade._value2member_map_]
    parts = []
    if codes:
        parts.append(Device.grade.in_(codes))
    if "NG" in vals:
        parts.append(Device.grade.is_(None))
    return or_(*parts) if parts else None


def _grade_passes(device, grades: set) -> bool:
    """Model Summary Grades filter: empty = every grade; "NG" = no grade set."""
    if not grades:
        return True
    g = getattr(device.grade, "value", device.grade) if device.grade else ""
    return (g or "NG") in grades


def _psiqc_queue():
    from routers.pre_sale_iqc import queue_device_ids
    return queue_device_ids()


@router.get("/sales/ready/barcodes")
async def ready_list_barcodes(
    request: Request,
    entity: str = "",
    touch: str = "",
    device_type: str = "",
    availability: str = "",
    grade: str = "",
    psiqc: str = "",
    tile: str = "",
    view: str = "",
    location: str = "",
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(ready_allowed),
):
    """Every ready-to-sale barcode, for "Select All" on the Ready to Sale table
    (and, since 2026-10-27, the Tags tab's Export of the filtered tags).

    With client-side DataTables every row existed in the DOM regardless of
    page, so ticking Select All selected every ready-to-sale device, not just
    the one page on screen. Server-side paging renders only the current page,
    so that behaviour needs the full barcode list from here instead — kept
    deliberately cheap (barcodes only) rather than reusing /data, which builds
    full row HTML per device.
    """
    entities = _entity_values(entity)
    barcodes = (await db.execute(
        select(Device.barcode).where(
            Device.current_stage == DeviceStage.ready_to_sale,
            Device.is_trashed == False,
            or_(Device.sub_lot_number.is_(None), Device.sub_lot_number == ""),
            *live_tag_filters(with_lot=False),   # no ETP / inactive (2026-11-26)
            *([Device.entity.in_(entities)] if entities else []),
            *([_touch_clause(touch)] if _touch_clause(touch) is not None else []),
            *([_device_type_expr.in_(_entity_values(device_type))] if _entity_values(device_type) else []),
            *([_avail_clause(availability)] if _avail_clause(availability) is not None else []),
            *([_grade_clause(grade)] if _grade_clause(grade) is not None else []),
            *([_location_clause(location)] if _location_clause(location) is not None else []),
            # Pre-Sale IQC page (2026-10-29): only its queued tags
            *([Device.id.in_(_psiqc_queue())] if psiqc == "1" else []),
            # Ready for Sale page filter (2026-12-11); not on Pre-Sale QC
            *([] if psiqc == "1" else _ready_pf(request.query_params)),
        )
    )).scalars().all()
    if psiqc == "1" and (tile or view):
        from routers.pre_sale_iqc import tile_sets, TILES
        rows = (await db.execute(select(Device.id, Device.barcode).where(Device.barcode.in_(barcodes)))).all()
        _c, sets = await tile_sets(db, [r[0] for r in rows])
        keep = {r[1] for r in rows}
        for k in (view, tile):
            if k in TILES:
                keep &= {r[1] for r in rows if r[0] in sets[k]}
        barcodes = [b for b in barcodes if b in keep]
    return {"barcodes": [b for b in barcodes if b]}


@router.get("/sales/ready/data")
async def ready_list_data(
    request: Request,
    draw: int = 1, start: int = 0, length: int = 25,
    entity: str = "",
    touch: str = "",
    device_type: str = "",
    availability: str = "",
    grade: str = "",
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(ready_allowed),
):
    return await ready_feed(request, draw, start, length, entity, touch, device_type, availability,
                            grade, db, current_user)


async def ready_feed(request, draw, start, length, entity, touch, device_type, availability, grade,
                     db, current_user, psiqc=False, psiqc_tile="", psiqc_view=""):
    """DataTables server-side feed for Ready to Sale. psiqc=True (Pre-Sale
    IQC page, routers/pre_sale_iqc.py, 2026-10-29): same rows, filters and
    tiles, with a Parts Requested column and the Start / Mark Complete /
    Request Part / Cancel actions in place of Sell; pricing follows the
    pre_sale_iqc module's Pricing tick.

    At ~4,500 ready-to-sale devices this table rendered every row into the
    HTML on every load. Rows now come a page at a time.

    Multi-Sell/Multi-Request select across ALL pages, not just the one on
    screen — a bulk tag upload can tick devices that server-side paging never
    renders. That selection is tracked client-side in a Set of barcodes rather
    than by reading checkbox state from the DOM, so it survives every page
    change; see readySelected in the template's script block.
    """
    from models.role_permissions import has_perm as _hp_sell
    _can_sell_row = _hp_sell(current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role), "sales", "add")
    from sqlalchemy import desc as _desc, asc as _asc
    from html import escape
    from models.role_permissions import has_perm as _hp

    role = getattr(current_user.role, "value", current_user.role)
    # Permission Matrix -> Ready to Sale -> Pricing: see AND set prices
    # (replaces the old Pricing Visibility tab, 2026-10-26).
    show_pricing = _hp(role, "pre_sale_iqc" if psiqc else "sales", "pricing")
    # Set price hidden on Ready for Sale (2026-10-29: row + bulk buttons).
    show_set_price = False
    rates = await load_ready_rates(db)

    # As-Is sub-lot devices (non-empty sub_lot_number) are locked to the As-Is
    # Lot table until released via "Open Tag" — excluded here so they never
    # also show in the Tag Table while still grouped.
    not_as_is = or_(Device.sub_lot_number.is_(None), Device.sub_lot_number == "")
    if psiqc:
        # Pre-Sale QC page (2026-12-11, Pankaj): a tag queued for Pre-Sale QC shows
        # there even when it sits in an As-Is sub-lot — otherwise Sales
        # Coordinator / Add Tags queues it but the page never lists it, and adding
        # it again says "already added".
        not_as_is = true()
    # Entity filter (multi-select above the table): applies to the rows, the
    # totals and the paging alike, so the table and its counts always agree.
    entities = _entity_values(entity)
    entity_filter = [Device.entity.in_(entities)] if entities else []
    # No External Partner Test / inactive tags (2026-11-26, Pankaj): ETP tags
    # go back through L1/L2 before they can reach Ready for Sale.
    entity_filter += live_tag_filters(with_lot=False)
    if _touch_clause(touch) is not None:
        entity_filter.append(_touch_clause(touch))
    if _entity_values(device_type):
        entity_filter.append(_device_type_expr.in_(_entity_values(device_type)))
    if _avail_clause(availability) is not None:          # Open / Blocked
        entity_filter.append(_avail_clause(availability))
    if _grade_clause(grade) is not None:                 # Grades (2026-10-27)
        entity_filter.append(_grade_clause(grade))
    # Location zone (2026-11-13) — read off the request so the Pre-Sale IQC
    # feed, which shares this function, gets it too.
    _loc_c = _location_clause(request.query_params.get("location", ""))
    if _loc_c is not None:
        entity_filter.append(_loc_c)
    if not psiqc:                    # Ready for Sale page filter (2026-12-11)
        entity_filter += _ready_pf(request.query_params)

    psiqc_counts = None
    if psiqc:
        # Pre-Sale IQC (2026-10-29): only tags in its queue; the four tiles
        # count them (with the filters above), and a clicked tile narrows the
        # table to its tags.
        from routers.pre_sale_iqc import queue_device_ids, tile_sets
        entity_filter.append(Device.id.in_(queue_device_ids()))
        # Assigned By filter (2026-12-11, Pankaj): the user who put the tag in
        # Pre-Sale QC, read off its latest Pre-Sale QC WorkID.
        _ab = [x for x in (request.query_params.get("assigned_by") or "").split(",") if x.strip()]
        if _ab:
            from models.work_order import WorkOrder as _WO
            _rn = func.row_number().over(partition_by=_WO.device_id, order_by=_WO.created_at.desc()).label("rn")
            _lw = select(_WO.device_id, _WO.created_by, _rn).where(_WO.stage == "psiqc").subquery()
            entity_filter.append(Device.id.in_(select(_lw.c.device_id).where(_lw.c.rn == 1, _lw.c.created_by.in_(_ab))))
        _ids = (await db.execute(
            select(Device.id).join(Lot, Device.lot_id == Lot.id)
            .where(Device.current_stage == DeviceStage.ready_to_sale, Device.is_trashed == False,  # noqa: E712
                   not_as_is, *entity_filter))).scalars().all()
        psiqc_counts, _sets = await tile_sets(db, _ids)
        for _k in (psiqc_view, psiqc_tile):            # tab (Assigned / Completed), then tile
            if _k:
                entity_filter.append(Device.id.in_(list(_sets[_k]) or [None]))

    base = (
        select(Device, Lot.lot_number, Lot.buying_price, Lot.qty, Lot.selling_price)
        .join(Lot, Device.lot_id == Lot.id)
        .where(Device.current_stage == DeviceStage.ready_to_sale, Device.is_trashed == False, not_as_is,
               *entity_filter)
    )
    count_q = select(func.count()).select_from(Device).where(
        Device.current_stage == DeviceStage.ready_to_sale, Device.is_trashed == False, not_as_is,
        *entity_filter)
    total = (await db.execute(count_q)).scalar() or 0

    search = (request.query_params.get("search[value]") or "").strip()
    search_filters = []
    if search:
        like = f"%{search}%"
        # Assigned user (2026-10-24): the search box also matches the
        # assigned user's name or username.
        assigned_match = Device.assigned_to_user_id.in_(
            select(User.id).where(or_(User.full_name.ilike(like), User.username.ilike(like))))
        search_filters.append(or_(
            Device.barcode.ilike(like), Device.brand.ilike(like), Device.model.ilike(like),
            assigned_match,
        ))
    # Without a search term this is the same query as the total above, and
    # DataTables asks on every draw — only pay for it when a term narrows the set.
    if search_filters:
        filtered_q = (
            select(func.count()).select_from(Device).join(Lot, Device.lot_id == Lot.id)
            .where(Device.current_stage == DeviceStage.ready_to_sale, Device.is_trashed == False,
                   not_as_is, *entity_filter, *search_filters)
        )
        filtered = (await db.execute(filtered_q)).scalar() or 0
    else:
        filtered = total

    # Tiles above the page (2026-10-28): the six device-type tiles,
    # INVENTORY STOCK (total / available / blocked) and GRADES > TAGS, all
    # counted from exactly the tags this table holds (filters + search).
    held = or_(Device.is_blocked.is_(True), Device.assigned_to_user_id.isnot(None))
    is_touch = func.coalesce(Device.touch_type == "touch", False)   # same rule as _touch_clause
    tiles = {"types": {}, "total": 0, "open": 0, "blocked": 0, "grades": {}, "touch": 0, "non_touch": 0}
    for dtype, is_held, grade, touch, n in (await db.execute(
        select(_device_type_expr, held, Device.grade, is_touch, func.count())
        .select_from(Device).join(Lot, Device.lot_id == Lot.id)
        .where(Device.current_stage == DeviceStage.ready_to_sale, Device.is_trashed == False,
               not_as_is, *entity_filter, *search_filters)
        .group_by(_device_type_expr, held, Device.grade, is_touch)
    )).all():
        k = (dtype or "").strip().lower()
        tiles["types"][k] = tiles["types"].get(k, 0) + n
        tiles["total"] += n
        tiles["blocked" if is_held else "open"] += n
        g = getattr(grade, "value", grade) or ""
        tiles["grades"][g] = tiles["grades"].get(g, 0) + n
        tiles["touch" if touch else "non_touch"] += n       # TOUCH TYPES tile

    col_map = {1: Device.barcode, 2: Lot.lot_number, 4: Device.brand, 5: Device.model, 8: Device.grade}
    if psiqc:   # Pre-Sale IQC: CPU + CPU Gen after Model (2026-10-29)
        # Status column after Tag (2026-11-03) shifts the rest by one.
        # Notes after Tag (2026-11-14) shifts the rest by one more.
        col_map = {1: Device.barcode, 4: Lot.lot_number, 6: Device.brand, 7: Device.model,
                   8: Device.cpu, 9: Device.generation, 12: Device.grade}
    if psiqc:   # Assigned By sorts by the date the tag was put in Pre-Sale QC (2026-12-11)
        from models.work_order import WorkOrder as _WO2
        col_map[19 if show_pricing else 18] = (select(func.max(_WO2.created_at))
                                               .where(_WO2.device_id == Device.id, _WO2.stage == "psiqc")
                                               .scalar_subquery())
    try:
        order_col = int(request.query_params.get("order[0][column]", 0))
    except ValueError:
        order_col = 0
    order_dir = request.query_params.get("order[0][dir]", "desc")
    sort_expr = col_map.get(order_col, Device.updated_at)
    order_by = _desc(sort_expr) if order_dir != "asc" else _asc(sort_expr)
    if order_col == 0:
        order_by = Device.updated_at.desc()

    rows = (await db.execute(
        base.where(*search_filters).order_by(order_by, Device.barcode)
        .offset(max(0, start)).limit(min(max(1, length), 5000))
    )).all()

    device_ids = [d.id for d, *_ in rows]
    approved_ids, requested_ids, rejected_notes_map = set(), set(), {}
    if device_ids:
        for did, st, notes in (await db.execute(
            select(TelecallerDispatchRequest.device_id, TelecallerDispatchRequest.status,
                   TelecallerDispatchRequest.rejected_notes)
            .where(TelecallerDispatchRequest.device_id.in_(device_ids))
        )).all():
            if st == "approved":
                approved_ids.add(str(did))
            elif st == "requested":
                requested_ids.add(str(did))
            elif st == "rejected":
                rejected_notes_map[str(did)] = notes or ""
    # Warranty (2026-11-27): only the warranty picked on the tag's latest sale.
    from utils.warranty import latest_sale_map, effective_warranty_for_sale
    warranty_map = {}
    for did, _sale in (await latest_sale_map(db, device_ids)).items():
        w = effective_warranty_for_sale(_sale)
        if w:
            warranty_map[did] = w

    # Location ID — reads the device's LATEST DeviceLocationLog entry first,
    # same as All Inventory / Device Detail / Inventory Manager (see
    # routers/devices.py's _build_location_map docstring) — Device.location_id
    # alone is only a fallback for a device with no log entry at all. Most
    # devices are assigned via the pickup-placeback flow, which only ever
    # writes the log, so reading Device.location_id directly left this column
    # blank for almost every real device.
    from routers.devices import _build_location_map
    log_map = await _build_location_map(db, device_ids)
    location_map = {did: v["unit_id"] for did, v in log_map.items() if v.get("unit_id")}
    missing_loc_ids = [d.id for d, *_ in rows if str(d.id) not in location_map and d.location_id]
    if missing_loc_ids:
        for did, unit_id in (await db.execute(
            select(Device.id, StorageLocation.unit_id)
            .join(StorageLocation, Device.location_id == StorageLocation.id)
            .where(Device.id.in_(missing_loc_ids))
        )).all():
            location_map[str(did)] = unit_id

    assigned_ids = {d.assigned_to_user_id for d, *_ in rows if d.assigned_to_user_id}
    assigned_name_map = {}
    if assigned_ids:
        assigned_name_map = {
            u.id: (u.full_name or u.username)
            for u in (await db.execute(select(User).where(User.id.in_(assigned_ids)))).scalars().all()
        }

    parts_badges, parts_data = await parts_display_map(db, device_ids)

    # QC Report column (2026-10-23): each tag's latest saved Stress / QC
    # result, previewed in a popup with Download / Print.
    qc_map = {}
    page_barcodes = [d.barcode for d, *_ in rows if d.barcode]
    if page_barcodes:
        from models.stress import StressTestResult
        for bc, rid, ov in (await db.execute(
            select(StressTestResult.barcode, StressTestResult.id, StressTestResult.overall_status)
            .where(StressTestResult.barcode.in_(page_barcodes))
            .order_by(StressTestResult.run_at.desc(), StressTestResult.id.desc())
        )).all():
            qc_map.setdefault(bc, (rid, ov))

    def esc(v):
        return escape(str(v)) if v is not None else ""

    # Repair cost per tag (2026-10-29, services/repair_cost.py) for the Min
    # Selling Price: Labor Rate by device type + Packing + Freight.
    from services.repair_cost import load_repair_rates, worked_l34_paint_ids
    _rr = await load_repair_rates(db)
    _worked, _l34, _paint = await worked_l34_paint_ids(db, device_ids)

    if psiqc:
        from routers.pre_sale_iqc import (psiqc_state_map, psiqc_parts_cell, psiqc_action_cell,
                                          psiqc_result_map, psiqc_notes_map)
        _ps_state, _ps_parts = await psiqc_state_map(db, device_ids)
        _ps_result = await psiqc_result_map(db, _ps_state)
        _ps_notes = await psiqc_notes_map(db, device_ids)
        # Assigned By (2026-12-11, Pankaj): who moved / assigned / added the tag to
        # Pre-Sale QC — the current WorkID's requester — and when.
        _ps_unames = {w.created_by for w in _ps_state.values() if w is not None and w.created_by}
        _ps_full = dict((await db.execute(select(User.username, User.full_name)
                                          .where(User.username.in_(list(_ps_unames) or [""])))).all()) if _ps_unames else {}
        _ps_edit = _hp(role, "pre_sale_iqc", "edit")
        # Edit pencil next to the Tag Number, same as L1/L2 (2026-11-16, Pankaj)
        from templates_config import templates as _tpl
        _spec_btn = _tpl.env.get_template("_tag_spec_edit.html").module.spec_edit_btn

    data = []
    for d, lot_number, buying_price, lot_qty, selling_price in rows:
        did = str(d.id)
        unit = unit_price(d, buying_price, lot_qty)
        if unit is None:
            unit_cost, cost_source = 0.0, "none"
        else:
            unit_cost, cost_source = float(unit), ("device" if d.device_price else "lot")
        # Min Selling Price = unit price + repair cost + margin for each item
        # (services/ready_pricing.py, services/repair_cost.py). A price saved
        # via "Set price" is an explicit override and always wins.
        auto_min = tag_min_price(unit, rates, _rr.cost(d, did in _worked, did in _l34, had_paint=did in _paint))
        gv = getattr(d.grade, "value", d.grade) if d.grade else ""
        gcls = ("success" if gv == "A" else "warning text-dark" if gv == "B" else
                "danger" if gv in ("C", "D", "scrap") else "secondary")
        approved, requested = did in approved_ids, did in requested_ids
        rejected_notes = rejected_notes_map.get(did)
        w = warranty_map.get(did)

        loc_name = location_map.get(did)
        assigned_name = assigned_name_map.get(d.assigned_to_user_id)
        cells = [
            (f'<input type="checkbox" class="form-check-input readyChk" value="{esc(d.barcode)}" '
             f'data-serial="{esc(d.serial_no or "")}">'),
            # Tag Number cell in the All Inventory style (2026-10-27): bold
            # monospace link, entity as small grey text underneath ("—" if none).
            (f'<span class="text-nowrap"><a href="/devices/{esc(d.barcode)}" class="font-monospace fw-bold text-decoration-none">{esc(d.barcode)}</a>'
             + touch_badge_html(d.touch_type) + flag_badge_html(d)
             + parts_badges.get(did, '')
             + (str(_spec_btn(d, True)) if psiqc and _ps_edit else '') + '</span>'
             + f'<div style="color:var(--bs-secondary, #999999);font-size:12px;">{esc(d.entity) if d.entity else "—"}</div>'),
            (f'<a href="/devices?lot={esc(lot_number)}" class="btn btn-sm py-0 px-2 small text-decoration-none" '
             f'style="background-color:var(--oxy-surface, #ffffff);border:1px solid var(--bs-secondary, #6C757D);color:var(--bs-secondary, #6C757D);">{esc(lot_number)}</a>'),
            f'<span class="font-monospace">{esc(loc_name)}</span>' if loc_name else '<span class="text-muted">—</span>',
            esc(d.brand or "—"), esc(d.model or "—"),
        ]
        if psiqc:   # Status after Tag (2026-11-03): Mark Complete's Pass / Fail
            _r = _ps_result.get(did)
            cells.insert(2, '<span class="badge bg-success">Pass</span>' if _r == "pass"
                         # completed before Pass / Fail existed (2026-12-01)
                         else '<span class="badge bg-success" title="Completed before Pass/Fail existed — counted as Pass">Pass</span>' if _r == "pass_old"
                         else '<span class="badge bg-danger">Fail</span>' if _r == "fail"
                         else '<span class="text-muted">—</span>')
            # Notes right after Tag (2026-11-14): from Send / Assign to Pre-Sale.
            _n = _ps_notes.get(did)
            cells.insert(2, (f'<div class="small text-wrap" style="max-width:220px;white-space:pre-wrap">{esc(_n)}</div>'
                             if _n else '<span class="text-muted">—</span>'))
        if psiqc:   # CPU + CPU Gen after Model (2026-10-29)
            cells += [esc(d.cpu or "—"), esc(d.generation or "—")]
        cells += [
            # "16 GB" / "256 GB" / "1 TB" — spaced, as everywhere else (2026-10-28)
            spec_cell(parts_data, d.id, "RAM", gb_text_spaced(d.ram_gb) or "—"),
            spec_cell(parts_data, d.id, "Hard Drive", gb_text_spaced(d.storage_gb) or "—"),
            f'<span class="badge bg-{gcls}">{esc(gv) or "—"}</span>',
        ]
        if show_pricing:
            if cost_source == "none":
                cells.append('<span class="text-muted">—</span>')
            else:
                avg = ' <span class="text-muted ms-1" style="font-size:.7rem">avg</span>' if cost_source == "lot" else ""
                cells.append(f'<span class="fw-semibold">₹{unit_cost:,.0f}{avg}</span>')
        cells.append(
            f'<span class="badge bg-{"success" if w["status"] == "active" else "secondary"}">{esc(w["label"])}</span>'
            if w else '<span class="text-muted">—</span>'
        )
        # Open/Blocked badge reflects Device.is_blocked directly — Blocked
        # while a Block Tags hold is open (see models/block_tags.py), Open
        # otherwise. The Name above it is Device.assigned_to_user_id, which
        # Block Tags' New Block Tags / Edit modals set to the Block For user
        # on top of however this page's own Assign action already sets it.
        # Since 2026-10-22 an assigned user also means Blocked (_is_held).
        assign_badge = ('<span class="badge bg-danger">Blocked</span>' if _is_held(d)
                         else '<span class="badge bg-success">Open</span>')
        cells.append(
            (esc(assigned_name) if assigned_name else '<span class="text-muted">—</span>')
            + f'<br>{assign_badge}'
        )
        from utils.amounts import amt as _amt   # 1.23 Lk on screen (2026-12-06)
        # Pricing View (2026-11-03): no price in the data at all without it
        # (the columns were only hidden in the browser before).
        if not show_pricing:
            cells.append('<span class="text-muted">—</span>')
        elif d.min_selling_price is not None:
            cells.append('₹' + _amt(d.min_selling_price))
        elif auto_min is not None:
            cells.append(
                '₹' + _amt(auto_min) +
                '<span class="text-muted ms-1" style="font-size:.7rem" '
                'title="Calculated: unit price + repair cost (labour + packing + freight) + margin. Use Set price to override.">auto</span>')
        else:
            cells.append('<span class="text-muted">—</span>')
        cells.append('₹' + _amt(d.max_selling_price) if (show_pricing and d.max_selling_price is not None)
                    else '<span class="text-muted">—</span>')
        qc = qc_map.get(d.barcode)
        if qc:
            ov = (qc[1] or "").upper()
            qcls = "success" if ov == "PASS" else "danger" if ov == "FAIL" else "warning text-dark" if ov else "secondary"
            cells.append(
                f'<button type="button" class="btn btn-sm btn-outline-primary py-0 qc-report-btn text-nowrap" '
                f'data-barcode="{esc(d.barcode)}" data-result="{qc[0]}" title="Preview QC Report">'
                f'<i class="bi bi-file-earmark-pdf me-1"></i>View</button>'
                # No "Pass" label (2026-10-30): a tag only reaches Ready for
                # Sale after passing, so only an unexpected result is shown.
                + (f'<br><span class="badge bg-{qcls}" style="font-size:.65rem">{esc(ov.replace("_", " "))}</span>'
                   if ov and ov != "PASS" else ''))
        else:
            cells.append('<span class="text-muted">—</span>')
        if psiqc:
            _w = _ps_state.get(d.id)
            _by = (_w.requested_by_name or _ps_full.get(_w.created_by) or _w.created_by) if _w is not None else None
            _at = (_w.assigned_at or _w.created_at) if _w is not None else None
            cells.append((f'<div class="text-nowrap">{esc(_by)}</div>' if _by else '<span class="text-muted">—</span>')
                         + (f'<div class="small text-muted text-nowrap">{_at.strftime("%d %b %Y %H:%M")}</div>' if _at else ''))
            cells.append(psiqc_parts_cell(d.barcode, _ps_parts.get(d.id)))
            cells.append(psiqc_action_cell(d.barcode, _ps_state.get(d.id), _ps_edit))
            data.append(cells)
            continue
        # Sell follows the Permission Matrix's Sales > Add tick (2026-10-25)
        action = (f'<a href="/sales/new?barcodes={esc(d.barcode)}&qty=1" class="btn btn-sm btn-success">Sell</a>'
                  if _can_sell_row else '')
        if approved:
            action += '<span class="badge bg-success align-self-center ms-1">Approved</span>'
        elif requested:
            action += '<span class="badge bg-warning text-dark align-self-center ms-1">Requested</span>'
        else:
            if rejected_notes is not None:
                action += f'<span class="badge bg-danger align-self-center ms-1" title="{esc(rejected_notes)}">Rejected</span>'
            action += (f'<button class="btn btn-sm btn-outline-primary ms-1 d-none" data-bs-toggle="modal" data-bs-target="#dispatchModal" '
                      f'data-barcode="{esc(d.barcode)}" data-model="{esc((d.brand or "") + " " + (d.model or ""))}">Request</button>')
        if show_set_price:  # Permission Matrix → Ready to Sale → Pricing
            action += (f'<button type="button" class="btn btn-sm btn-outline-dark ms-1 tag-set-price-btn" '
                      f'data-barcode="{esc(d.barcode)}" '
                      f'data-min="{d.min_selling_price if d.min_selling_price is not None else ""}" '
                      f'data-auto="{auto_min if auto_min is not None else ""}" '
                      f'data-max="{d.max_selling_price if d.max_selling_price is not None else ""}">Set price</button>')
        cells.append(f'<div class="d-flex gap-1 flex-nowrap text-nowrap">{action}</div>')
        data.append(cells)

    return {"draw": draw, "recordsTotal": total, "recordsFiltered": filtered, "data": data, "tiles": tiles,
            **({"psiqc_tiles": psiqc_counts} if psiqc else {})}


@router.get("/sales/ready", response_class=HTMLResponse)
async def ready_list(request: Request, db: AsyncSession = Depends(get_db),
                     current_user: User = Depends(ready_allowed)):
    # Tag Wise Table opens with OxyPC Computers + Renew Circuits ticked (2026-11-04),
    # same default as the Dashboard / All Inventory.
    from utils.master_data import default_entity_selection
    # Entity (2026-11-17, Pankaj): the user's profile Entity when set, else
    # the OxyPC + Renew Circuits default.
    return await _ready_page(request, db, current_user, "sales/ready_list.html",
                             extra={"entity_default": (await _profile_entity(db, current_user)
                                                       or await default_entity_selection(db)),
                                    # Counter Sales opens on the Tags tab; everyone
                                    # else on Model Summary (2026-11-12, Pankaj).
                                    "tags_first": getattr(current_user.role, "value", current_user.role) == "counter_sales"},
                             page_filter=True)


@router.get("/sales/lots", response_class=HTMLResponse)
async def ready_lots(request: Request, db: AsyncSession = Depends(get_db),
                     current_user: User = Depends(ready_allowed)):
    """Ready for Sale - Lots (2026-10-27): the As-Is Lot table and the As-Is
    Model Summary, moved off /sales/ready onto their own page. Same data and
    filters (al_* / am_* query params) as before."""
    return await _ready_page(request, db, current_user, "sales/ready_lots.html", page_filter=True)


def _ready_pf(qp) -> list:
    from routers.devices import ready_pf_clauses
    return ready_pf_clauses(qp)


async def _ready_page(request: Request, db: AsyncSession, current_user: User, template: str,
                      extra: dict | None = None, page_filter: bool = False):
    # Per-tab filters (Touch Type + Entity) for the three server-rendered tabs:
    # ms_* = Ready for Sale Model Summary, al_* = As-Is Lot, am_* = As-Is
    # Model Summary. The Tag table filters through /sales/ready/data instead.
    qp = request.query_params
    # Entity (2026-11-17, Pankaj): each tab opens on the user's profile Entity;
    # a present-but-empty value (filter cleared) means all entities.
    _pe = await _profile_entity(db, current_user)
    ent = {k: (qp.get(k, "") if k in qp else _pe) for k in ("ms_entity", "al_entity", "am_entity")}
    # Page filter (2026-12-11, Pankaj; Ready for Sale Tags / Lots, not Pre-Sale
    # QC): All Inventories' filters on top of the page, applied to every tab;
    # Entity opens on the profile Entity. The tabs' own Entity filters go.
    pf, pf_where = {}, []
    if page_filter:
        from routers.devices import READY_PF_KEYS, ready_pf_clauses
        pf = {k: (qp.get(k, "") or "").strip() for k in READY_PF_KEYS}
        if "pf_entity" not in qp:          # same opening Entity as All Inventories
            from utils.master_data import default_entity_selection
            pf["pf_entity"] = _pe or await default_entity_selection(db) or ""
        pf_where = ready_pf_clauses(pf)
        ent = {k: qp.get(k, "") for k in ("ms_entity", "al_entity", "am_entity")}
    ms_touch, ms_entities = qp.get("ms_touch", ""), _entity_values(ent["ms_entity"])
    al_touch, al_entities = qp.get("al_touch", ""), _entity_values(ent["al_entity"])
    am_touch, am_entities = qp.get("am_touch", ""), _entity_values(ent["am_entity"])
    # Grades filter on the two Model Summary tabs: A/B/C/D/E, "NG" = no grade.
    ms_grades = set(_entity_values(qp.get("ms_grade", "")))
    am_grades = set(_entity_values(qp.get("am_grade", "")))
    ms_dtypes = _entity_values(qp.get("ms_dtype", ""))
    ms_avail = qp.get("ms_avail", "")     # Availability: open / blocked (2026-10-22)
    ms_locs = set(_entity_values(qp.get("ms_loc", "")))   # Location zones (2026-11-13)
    al_dtypes = _entity_values(qp.get("al_dtype", ""))
    # As-Is Lot Grades + Availability filters (2026-10-28) — same as the Tag
    # table's: a lot shows only its tags that pass, like the other filters.
    al_grades = set(_entity_values(qp.get("al_grade", "")))
    al_avail = qp.get("al_avail", "")
    am_dtypes = _entity_values(qp.get("am_dtype", ""))
    ms_makes, am_makes = set(_entity_values(qp.get("ms_make", ""))), set(_entity_values(qp.get("am_make", "")))
    ms_stocks, am_stocks = set(_entity_values(qp.get("ms_stock", ""))), set(_entity_values(qp.get("am_stock", "")))
    am_avail = qp.get("am_avail", "")
    am_locs = set(_entity_values(qp.get("am_loc", "")))
    result = await db.execute(
        select(Device, Lot.lot_number, Lot.buying_price, Lot.qty, Lot.selling_price)
        .join(Lot, Device.lot_id == Lot.id)
        .where(Device.current_stage == DeviceStage.ready_to_sale, Device.is_trashed == False, *pf_where)
        .order_by(Device.updated_at.desc())
    )
    devices = result.all()

    # ── Model Summary for Ready to Sale: one row per (model, brand), aggregated
    # purchase/sale price using the same per-device-else-lot-average logic as
    # the main table's Unit Cost column. ──────────────────────────────────────
    # Two summaries (2026-10-10): "Ready for Sale Model Summary" covers only
    # the Ready for Sale tags (no sub-lot) and "As-Is Model Summary" only the
    # As-Is tags (sub-lot set), each shown in the tab next to its own table.
    # One row per configuration (Model + Make + CPU + Gen + RAM + Storage).
    #   Total Quantity    = tags of that configuration Ready for Sale now,
    #                       with the split by grade (A 3, B 2, ...) under it.
    #                       (The Sold count shown here before was removed by
    #                       request, 2026-10-13.)
    #   Total Purchase    = sum of unit prices (device price, else lot average)
    #   Min Selling Price = sum of the tags' own Min Selling Price (a saved
    #                       "Set price" wins, else the same formula as the
    #                       Tag table: unit price + Other Rates + margin)
    summary_rates = await load_ready_rates(db)
    # Repair cost per tag for the summaries' Min Selling Price (2026-10-29).
    from services.repair_cost import load_repair_rates, worked_l34_paint_ids
    _rr = await load_repair_rates(db)
    _worked, _l34, _paint = await worked_l34_paint_ids(db, [r[0].id for r in devices])

    # Storage is one text (2026-10-29, utils/device_spec.storage_display): it
    # was Storage GB + Storage Type, and a size typed into Storage Type showed
    # twice ("256 GB 256 GB") and split one configuration into two rows.
    def _cfg_key(model, brand, cpu, ram_gb, storage, generation=None):
        # CPU / Gen as one label each (2026-11-17, Pankaj): "I7", "i7" and
        # "i7 10th" (Gen 10th) were separate rows of the same configuration.
        from utils.device_spec import cpu_label, gen_label
        return ((model or "Unknown Model"), (brand or "Unknown Make"), cpu_label(cpu, generation),
                ram_gb or 0, storage or "", "",
                gen_label(generation))

    # Entity short names for the Model Summary entity pills (2026-10-27).
    # Labels OxyPC / Renew / Deshwal (2026-12-06), shared with the badges.
    from utils.entity_labels import entity_label as _entity_label
    _ENTITY_ORDER = ["OxyPC", "Renew", "Deshwal", "UN"]

    def _entity_short(name):
        n = (name or "").strip()
        if not n:
            return "UN"                       # no entity set = Unassigned
        return _entity_label(n)

    # Location zone per tag for the Model Summary "Location" column
    # (2026-11-03): Showroom / TRC Floor counts, any other zone below them.
    from models.location import ZONE_LABELS, ZoneType
    _zone_by_dev = dict((await db.execute(
        select(Device.id, StorageLocation.zone)
        .join(StorageLocation, Device.location_id == StorageLocation.id)
        .where(Device.current_stage == DeviceStage.ready_to_sale, Device.is_trashed == False)
    )).all())
    _ZONE_MAIN = [ZONE_LABELS[ZoneType.showroom], ZONE_LABELS[ZoneType.workshop]]

    def _zone_label(device):
        _z = _zone_by_dev.get(device.id)
        return ZONE_LABELS.get(_z, getattr(_z, "value", _z)) if _z else "No Location"

    def _build_model_summary(rows):
        summary: dict = {}
        for device, lot_number, buying_price, lot_qty, selling_price in rows:
            unit = unit_price(device, buying_price, lot_qty)
            unit_cost = float(unit) if unit is not None else 0.0
            if device.min_selling_price is not None:
                tag_min = float(device.min_selling_price)
            else:
                # As-Is tags (sub-lot) carry no labour — sold as-is, not repaired.
                _did = str(device.id)
                _auto = tag_min_price(unit, summary_rates,
                                      _rr.cost(device, _did in _worked, _did in _l34,
                                               labour_ok=not (device.sub_lot_number or "").strip(),
                                               had_paint=_did in _paint))
                tag_min = float(_auto) if _auto is not None else None
            key = _cfg_key(device.model, device.brand, device.cpu, device.ram_gb,
                           storage_display(device), device.generation)
            g = summary.setdefault(key, {
                "key": key, "model": key[0], "make": key[1],
                "device_type": device.device_type or device.sub_category or "—",
                "cpu": key[2] or "—",
                "gen": key[6] or "—",
                "ram": f"{key[3]} GB" if key[3] else "—",
                "storage": key[4] or "—",
                "total_count": 0, "total_purchase_price": 0.0,
                "min_total": 0.0, "min_units": [], "barcodes": [], "grade_counts": {},
                "open_count": 0, "blocked_count": 0, "entity_counts": {},
                "zone_counts": {}, "touch_counts": {}, "dtype_counts": {},
            })
            # Touch Type + Device Type as counts in the row (2026-11-16, Pankaj)
            _t = "T" if (device.touch_type or "").strip().lower() == "touch" else "NT"
            g["touch_counts"][_t] = g["touch_counts"].get(_t, 0) + 1
            _dt = _device_type_of(device) or "—"
            g["dtype_counts"][_dt] = g["dtype_counts"].get(_dt, 0) + 1
            _z = _zone_by_dev.get(device.id)
            _zl = ZONE_LABELS.get(_z, getattr(_z, "value", _z)) if _z else "No Location"
            g["zone_counts"][_zl] = g["zone_counts"].get(_zl, 0) + 1
            g["total_count"] += 1
            g["blocked_count" if _is_held(device) else "open_count"] += 1
            grade = getattr(device.grade, "value", device.grade) if device.grade else ""
            g["grade_counts"][grade] = g["grade_counts"].get(grade, 0) + 1
            ent = (device.entity or "").strip()
            ec = g["entity_counts"].setdefault(_entity_short(ent), [0, ent or "Unassigned"])
            ec[0] += 1
            g["total_purchase_price"] += unit_cost
            if tag_min is not None:
                g["min_total"] += tag_min
                g["min_units"].append(tag_min)
            g["barcodes"].append(device.barcode)
        out = sorted(summary.values(), key=lambda g: g["total_count"], reverse=True)
        for g in out:
            g["min_lo"] = min(g["min_units"]) if g["min_units"] else None
            g["min_hi"] = max(g["min_units"]) if g["min_units"] else None
            g["min_missing"] = g["total_count"] - len(g["min_units"])
            # Grades in fixed order (A, B, C, D, E, then no grade), only
            # the ones this configuration has: [(label, count, badge class)].
            # Entity pills: OxyPC, Renew, Deshwal, UN first, then any other entity —
            # [(short, count, full name)].
            ecs = g.pop("entity_counts")
            g["entities"] = sorted(
                ((k, v[0], v[1]) for k, v in ecs.items()),
                key=lambda e: (_ENTITY_ORDER.index(e[0]) if e[0] in _ENTITY_ORDER else 99, e[0]))
            # Showroom and TRC Floor always (0 when none), then any other zone.
            tc = g.pop("touch_counts")
            g["touch"] = [(k, tc[k]) for k in ("T", "NT") if tc.get(k)]
            dc = g.pop("dtype_counts")
            g["dtypes"] = sorted(dc.items(), key=lambda e: (-e[1], e[0]))
            zc = g.pop("zone_counts")
            g["zones"] = [(z, zc.get(z, 0)) for z in _ZONE_MAIN] + sorted(
                ((z, n) for z, n in zc.items() if z not in _ZONE_MAIN),
                key=lambda e: (e[0] == "No Location", e[0]))
            gc = g.pop("grade_counts")
            g["grades"] = [
                (label, gc[code], cls) for code, label, cls in _SUMMARY_GRADES if gc.get(code)
            ]
        return out

    # Make + Stock Type filters (2026-11-16, Pankaj): both Model Summaries now
    # have the same 8 filters as All Inventory's.
    from routers.devices import stock_type_key as _stk

    def _ms_extra(d, makes, stocks):
        if makes and (d.brand or "Unknown Make") not in makes:
            return False
        if stocks and _stk(d.current_stage, d.sub_lot_number) not in stocks:
            return False
        return True
    # Rows passing every Model Summary filter except Grade — the grade tabs'
    # counts (2026-11-17, Pankaj) come from these, the table from the grade-filtered ones.
    _ms_base = [r for r in devices if not (r[0].sub_lot_number or "").strip()
                and _row_passes(r[0], ms_touch, ms_entities, ms_dtypes)
                and _avail_passes(r[0], ms_avail)
                and (not ms_locs or _zone_label(r[0]) in ms_locs)
                and _ms_extra(r[0], ms_makes, ms_stocks)]
    _am_base = [r for r in devices if (r[0].sub_lot_number or "").strip()
                and _row_passes(r[0], am_touch, am_entities, am_dtypes)
                and _avail_passes(r[0], am_avail)
                and (not am_locs or _zone_label(r[0]) in am_locs)
                and _ms_extra(r[0], am_makes, am_stocks)]
    model_summary_ready = _build_model_summary([r for r in _ms_base if _grade_passes(r[0], ms_grades)])
    model_summary_as_is = _build_model_summary([r for r in _am_base if _grade_passes(r[0], am_grades)])

    def _grade_tabs(rows):
        """[(code, label, tags)] for the Model Summary grade tabs: All, then
        each grade that has tags (A..E, then No grade)."""
        c: dict = {}
        for r in rows:
            g = getattr(r[0].grade, "value", r[0].grade) if r[0].grade else ""
            c[g or "NG"] = c.get(g or "NG", 0) + 1
        order = [code or "NG" for code, _l, _c in _SUMMARY_GRADES]
        tabs = [("", "All", len(rows))]
        tabs += [(k, ("No grade" if k == "NG" else k), c[k]) for k in order if c.get(k)]
        tabs += [(k, k, n) for k, n in c.items() if k not in order and n]
        return tabs
    ms_grade_tabs, am_grade_tabs = _grade_tabs(_ms_base), _grade_tabs(_am_base)


    # Dispatch-request state (approved/requested/rejected) and warranty used to
    # be computed here for every ready-to-sale device (~4,500 with no filter),
    # purely to feed the old inline table's rows. Both now live in
    # /sales/ready/data, built per page instead of for the whole set.
    device_ids = [d.id for d, *_ in devices]

    # ── Interested dealers banner: open CRM sales opps matching ready device types ──
    ready_device_types = {d.device_type for d, *_ in devices if d.device_type}
    interested_dealers: list = []
    if ready_device_types:
        opps = (await db.execute(
            select(CRMSalesOpportunity, CRMContact.company_name, CRMContact.phone)
            .outerjoin(CRMContact, CRMSalesOpportunity.contact_id == CRMContact.id)
            .where(
                CRMSalesOpportunity.device_type.in_(ready_device_types),
                CRMSalesOpportunity.stage.notin_(["won", "lost", "closed"]),
            )
            .order_by(CRMSalesOpportunity.priority.desc(), CRMSalesOpportunity.updated_at.desc())
            .limit(20)
        )).all()
        interested_dealers = [
            {
                "opp_number": opp.opp_number,
                "title": opp.title,
                "device_type": opp.device_type,
                "grade": opp.grade_required or "Any",
                "qty": opp.required_qty,
                "budget": opp.budget_per_unit,
                "stage": opp.stage,
                "priority": opp.priority,
                "company": company or "Unknown",
                "phone": phone or "",
            }
            for opp, company, phone in opps
        ]

    # ── Ready to Sale As-Is Lot: one row per (Lot, Sub-Lot) pair that
    # currently has ready-to-sale stock. Built from `devices` above (already
    # stage-filtered) for Availability/Device Type/Min-Max Price, plus one
    # extra query for Total Quantities — the same (lot_id, sub_lot_number)
    # pair's device count across EVERY stage, not just ready-to-sale. ───────
    from collections import Counter
    as_is_groups: dict = {}
    for device, lot_number, buying_price, lot_qty, _selling_price in devices:
        if not device.sub_lot_number:
            continue
        if not _row_passes(device, al_touch, al_entities, al_dtypes):
            continue
        if not _grade_passes(device, al_grades) or not _avail_passes(device, al_avail):
            continue
        key = (device.lot_id, device.sub_lot_number)
        g = as_is_groups.setdefault(key, {
            "lot_number": lot_number, "device_types": Counter(), "grades": Counter(), "touch": 0, "non_touch": 0,
            "models": Counter(), "model_configs": Counter(),
            "cpus": set(), "rams": set(), "storages": set(),
            "availability": 0, "barcodes": [], "unit_prices": [], "max_prices": [],
            "assigned_to_user_id": device.assigned_to_user_id,
        })
        # device_type is blank on a lot of real records; sub_category ("Laptop"/
        # "Desktop"/"TFT"/...) is populated far more often and means the same
        # thing — same fallback templates/sales/detail.html already uses.
        g["device_types"][device.device_type or device.sub_category or "—"] += 1
        g["grades"][getattr(device.grade, "value", device.grade) or ""] += 1
        g["touch" if device.touch_type == "touch" else "non_touch"] += 1
        if device.model:
            g["models"][device.model] += 1
        # Model Names popup: one line per configuration + grade.
        _grade = getattr(device.grade, "value", device.grade) if device.grade else ""
        g["model_configs"][(
            device.model or "—", device.brand or "—",
            device.device_type or device.sub_category or "—",
            (device.cpu or "").strip() or "—", (device.generation or "").strip() or "—",
            f"{device.ram_gb} GB" if device.ram_gb else "—",
            storage_display(device) or "—",
            "NG" if not _grade else ("Scrap" if _grade == "scrap" else _grade),
        )] += 1
        if device.cpu:
            g["cpus"].add(device.cpu)
        if device.ram_gb:
            g["rams"].add(f"{device.ram_gb} GB")
        if storage_display(device):
            g["storages"].add(storage_display(device))
        g["availability"] += 1
        # Packing / Freight ticked "On As-Is Lot" (2026-10-29): per tag, added
        # to the lot's Min Selling Price. No labour on As-Is lots.
        g["pf"] = g.get("pf", 0) + _rr.packing_for(device) + _rr.freight_for(device)
        g["barcodes"].append(device.barcode)
        g["unit_prices"].append(unit_price(device, buying_price, lot_qty))
        if device.max_selling_price is not None:
            g["max_prices"].append(float(device.max_selling_price))
        # First device in the group wins — sub-lots are assigned in bulk
        # (GRN Post-IQC / Transfers), so every device normally agrees anyway.
        if g["assigned_to_user_id"] is None and device.assigned_to_user_id is not None:
            g["assigned_to_user_id"] = device.assigned_to_user_id

    as_is_lots = []
    if as_is_groups:
        lot_ids = list({lid for lid, _ in as_is_groups.keys()})
        total_rows = (await db.execute(
            select(Device.lot_id, Device.sub_lot_number, func.count(Device.id))
            .where(Device.lot_id.in_(lot_ids), Device.sub_lot_number.isnot(None),
                   Device.sub_lot_number != "", Device.is_active == True)  # noqa: E712
            .group_by(Device.lot_id, Device.sub_lot_number)
        )).all()
        total_map = {(lid, sl): c for lid, sl, c in total_rows}

        rates = await load_ready_rates(db)
        override_map = {
            (o.lot_id, o.sub_lot_number): o
            for o in (await db.execute(
                select(AsIsLotPrice).where(AsIsLotPrice.lot_id.in_(lot_ids))
            )).scalars().all()
        }

        assigned_ids = {g["assigned_to_user_id"] for g in as_is_groups.values() if g["assigned_to_user_id"]}
        user_name_map = {}
        if assigned_ids:
            user_name_map = {
                u.id: (u.full_name or u.username)
                for u in (await db.execute(select(User).where(User.id.in_(assigned_ids)))).scalars().all()
            }

        for (lot_id, sub_lot), g in as_is_groups.items():
            device_type_breakdown = [{"name": n, "count": c} for n, c in sorted(g["device_types"].items())]
            model_breakdown = [{"name": n, "count": c} for n, c in sorted(g["models"].items())]
            _grade_order = {"A": 0, "B": 1, "C": 2, "D": 3, "E": 4, "Scrap": 5, "NG": 6}
            model_details = [
                {"model": k[0], "make": k[1], "device_type": k[2], "cpu": k[3], "gen": k[4],
                 "ram": k[5], "storage": k[6], "grade": k[7], "qty": c}
                for k, c in sorted(g["model_configs"].items(),
                                   key=lambda kc: (kc[0][0], kc[0][1], kc[0][2], kc[0][3], kc[0][4],
                                                   kc[0][5], kc[0][6], _grade_order.get(kc[0][7], 9)))
            ]
            # Lot Price = what the available tags are worth together (sum of
            # their unit prices); Min Selling Price = Lot Price + As-Is margin
            # unless "Set price" saved an explicit override for this lot.
            priced = [u for u in g["unit_prices"] if u is not None]
            lot_total = lot_price(priced) if priced else None
            auto_min = as_is_min_price(lot_total, rates, g.get("pf", 0)) if lot_total is not None else None
            override = override_map.get((lot_id, sub_lot))
            override_min = override.min_selling_price if override else None
            override_max = override.max_selling_price if override else None
            as_is_lots.append({
                "lot_id": str(lot_id), "lot_number": g["lot_number"],
                "sub_lot_number": sub_lot,
                "device_type_breakdown": device_type_breakdown,
                # Grade counts of the lot's ready tags — Lots page tiles (2026-10-28).
                "grade_counts": dict(g["grades"]),
                "touch_count": g["touch"], "non_touch_count": g["non_touch"],
                "device_type_count": len(device_type_breakdown),
                "model_breakdown": model_breakdown,
                "model_details": model_details,
                "model_count": len(model_breakdown),
                "cpu": ", ".join(sorted(g["cpus"])),
                "ram": ", ".join(sorted(g["rams"])),
                "storage": ", ".join(sorted(g["storages"])),
                "total_qty": total_map.get((lot_id, sub_lot), g["availability"]),
                "availability": g["availability"],
                "lot_price": float(lot_total) if lot_total is not None else None,
                "min_price": float(override_min if override_min is not None else auto_min)
                             if (override_min is not None or auto_min is not None) else None,
                "min_is_auto": override_min is None,
                "min_override": str(override_min) if override_min is not None else "",
                "min_auto": str(auto_min) if auto_min is not None else "",
                "max_price": float(override_max) if override_max is not None
                             else (max(g["max_prices"]) if g["max_prices"] else None),
                "max_override": str(override_max) if override_max is not None else "",
                "barcodes": g["barcodes"],
                "assigned_to_name": user_name_map.get(g["assigned_to_user_id"], "—"),
                "assigned_to_user_id": str(g["assigned_to_user_id"]) if g["assigned_to_user_id"] else "",
            })
        as_is_lots.sort(key=lambda r: (r["lot_number"] or "", r["sub_lot_number"] or ""))

    from utils.master_data import entity_values
    return templates.TemplateResponse(template, {
        "entity_options": await entity_values(db),
        "request": request, "devices": devices, "current_user": current_user,
        "interested_dealers": interested_dealers,
        "model_summary_ready": model_summary_ready,
        "ms_grade_tabs": ms_grade_tabs, "am_grade_tabs": am_grade_tabs,
        "model_summary_as_is": model_summary_as_is,
        "f": {"ms_touch": ms_touch, "ms_avail": ms_avail, "ms_entity": ent["ms_entity"],
              "al_touch": al_touch, "al_entity": ent["al_entity"],
              "al_grade": qp.get("al_grade", ""), "al_avail": al_avail,
              "am_touch": am_touch, "am_entity": ent["am_entity"],
              "ms_dtype": qp.get("ms_dtype", ""), "al_dtype": qp.get("al_dtype", ""),
              "am_dtype": qp.get("am_dtype", ""),
              "ms_grade": qp.get("ms_grade", ""), "am_grade": qp.get("am_grade", ""),
              "ms_loc": qp.get("ms_loc", ""),
              "ms_make": qp.get("ms_make", ""), "am_make": qp.get("am_make", ""),
              "ms_stock": qp.get("ms_stock", ""), "am_stock": qp.get("am_stock", ""),
              "am_avail": am_avail, "am_loc": qp.get("am_loc", "")},
        "make_options": sorted({(r[0].brand or "Unknown Make") for r in devices}, key=str.lower),
        "stock_type_options": [("finish_good", "Finish Good"), ("as_is", "As-Is"), ("in_progress", "In Progress")],
        "location_options": location_zone_options(),
        "summary_grade_options": [(code or "NG", label if code else "NG (No grade)")
                                  for code, label, _cls in _SUMMARY_GRADES],
        # Device Type filter options: the types actually present in Ready to Sale.
        "device_type_options": sorted({_device_type_of(r[0]) for r in devices if _device_type_of(r[0])}),
        "ready_tag_count": sum(1 for r in devices if not (r[0].sub_lot_number or "").strip()),
        "as_is_tag_count": sum(1 for r in devices if (r[0].sub_lot_number or "").strip()),
        "as_is_lots": as_is_lots,
        # Assigned To choices for the admin-only As-Is Lot Edit modal.
        "as_is_assign_users": (await db.execute(
            select(User).where(User.status == True).order_by(User.full_name)  # noqa: E712
        )).scalars().all() if current_user.role == UserRole.admin else [],
        "page_filter": page_filter, "pf": pf,
        **(await _pf_options(db) if page_filter else {}),
        **(extra or {}),
    })


async def _pf_options(db) -> dict:
    """Choices for the Ready for Sale page filter — the same lists All
    Inventories uses (Lot: lots that have Ready-for-Sale tags)."""
    from routers.devices import _zone_dropdown_options
    from models.location import ZONE_LABELS
    from utils.master_data import master_values
    lots = (await db.execute(
        select(Lot.lot_number).join(Device, Device.lot_id == Lot.id)
        .where(Device.current_stage == DeviceStage.ready_to_sale, Device.is_trashed == False)  # noqa: E712
        .distinct().order_by(Lot.lot_number))).scalars().all()
    return {"pf_lot_choices": [l for l in lots if l], "pf_zone_choices": await _zone_dropdown_options(db),
            "pf_zone_labels": ZONE_LABELS, "pf_device_type_options": await master_values(db, "device_type")}


def _role_can_set_price(user) -> bool:
    """Master Data → Pricing Visibility → Set Price, enforced on the server too
    so a hidden button can't be bypassed with a direct request."""
    from models.role_permissions import has_perm as _hp
    return _hp(getattr(user.role, "value", user.role), "sales", "pricing_add")   # Pricing Add (2026-11-03)


@router.post("/sales/ready/as-is-lot/price")
async def set_as_is_lot_price(
    request: Request,
    lot_id: str = Form(...),
    sub_lot_number: str = Form(...),
    min_selling_price: str = Form(""),
    max_selling_price: str = Form(""),
    back: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
):
    """Ready to Sale As-Is Lot table's Set price modal — stores a LOT-level
    Min/Max Selling Price override for this (Lot, Sub-Lot) pair in
    as_is_lot_prices, replacing the table's computed Min Selling Price (Lot
    Price + As-Is margin). Both fields blank clears the override and the lot
    goes back to the formula. Deliberately not written to Device.min_selling_
    price: that column is per-tag, and a lot total there would become every
    tag's price once the lot is opened."""
    # The As-Is Lot table lives on its own page, /sales/lots (2026-10-27):
    # its modal posts back=lots so the redirect returns there.
    page = "/sales/lots" if back == "lots" else "/sales/ready"
    if not _role_can_set_price(current_user):
        return RedirectResponse(url=f"{page}?error=Your+role+cannot+set+prices", status_code=302)
    try:
        lid = _uuid.UUID(lot_id)
    except ValueError:
        return RedirectResponse(url=f"{page}?error=Invalid+lot", status_code=302)
    sub_lot = sub_lot_number.strip()
    if not sub_lot:
        return RedirectResponse(url=f"{page}?error=Missing+Sub-Lot+Number", status_code=302)
    try:
        min_val = Decimal(min_selling_price) if min_selling_price.strip() else None
        max_val = Decimal(max_selling_price) if max_selling_price.strip() else None
    except Exception:
        return RedirectResponse(url=f"{page}?error=Invalid+price", status_code=302)

    existing = (await db.execute(
        select(AsIsLotPrice).where(AsIsLotPrice.lot_id == lid,
                                   AsIsLotPrice.sub_lot_number == sub_lot)
    )).scalar_one_or_none()
    old_value = ({"min_selling_price": str(existing.min_selling_price)
                  if existing.min_selling_price is not None else None,
                  "max_selling_price": str(existing.max_selling_price)
                  if existing.max_selling_price is not None else None}
                 if existing else None)

    if min_val is None and max_val is None:
        if existing:
            await db.delete(existing)
    elif existing:
        existing.min_selling_price = min_val
        existing.max_selling_price = max_val
        existing.updated_by = current_user.username
    else:
        db.add(AsIsLotPrice(lot_id=lid, sub_lot_number=sub_lot,
                            min_selling_price=min_val, max_selling_price=max_val,
                            updated_by=current_user.username))

    await audit(db, user=current_user, action="AS_IS_LOT_PRICE_SET",
                # record_id is VARCHAR(50): the lot id alone fits; the Sub-Lot
                # Number lives in the logged values (lot id + ":" + Sub-Lot
                # overflowed for any Sub-Lot over 13 characters).
                table_name="as_is_lot_prices", record_id=str(lot_id),
                old_value=old_value,
                new_value={"sub_lot_number": sub_lot, "min_selling_price": str(min_val) if min_val is not None else None,
                           "max_selling_price": str(max_val) if max_val is not None else None},
                request=request)
    await db.commit()
    return RedirectResponse(url=f"{page}?success=Selling+price+updated", status_code=302)


@router.post("/sales/ready/as-is-lot/edit")
async def edit_as_is_lot(
    request: Request,
    lot_id: str = Form(...),
    sub_lot_number: str = Form(...),
    new_sub_lot_number: str = Form(...),
    assigned_to_user_id: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.admin)),
):
    """Ready to Sale As-Is Lot table's Edit button (admin only): change the
    Sub-Lot Number and/or Assigned To of every tag in this (Lot, Sub-Lot) —
    the whole group regardless of stage, same scope as Open Tag, so the lot
    never ends up split. A saved lot price moves with a renamed sub-lot.
    Renaming onto a Sub-Lot Number the lot already has is refused (that would
    merge two lots)."""
    try:
        lid = _uuid.UUID(lot_id)
    except ValueError:
        return JSONResponse({"ok": False, "error": "Invalid lot"}, status_code=400)
    old_sub = sub_lot_number.strip()
    new_sub = re.sub(r"\s+", " ", new_sub_lot_number).strip()
    if not old_sub or not new_sub:
        return JSONResponse({"ok": False, "error": "Enter a Sub-Lot Number."}, status_code=400)
    if len(new_sub) > 50:
        return JSONResponse({"ok": False, "error": "Sub-Lot Number can be at most 50 characters."}, status_code=400)
    assign_uid = None
    if assigned_to_user_id.strip():
        try:
            assign_uid = _uuid.UUID(assigned_to_user_id.strip())
        except ValueError:
            return JSONResponse({"ok": False, "error": "Invalid user"}, status_code=400)
        if not (await db.execute(select(User.id).where(User.id == assign_uid))).scalar_one_or_none():
            return JSONResponse({"ok": False, "error": "User not found"}, status_code=400)

    group = (Device.lot_id == lid, Device.sub_lot_number == old_sub, Device.is_trashed == False)  # noqa: E712
    before = (await db.execute(
        select(Device.assigned_to_user_id, func.count(Device.id)).where(*group)
        .group_by(Device.assigned_to_user_id)
    )).all()
    if not before:
        return JSONResponse({"ok": False, "error": "No tags found for this Sub-Lot"}, status_code=404)
    renamed = new_sub != old_sub
    if renamed:
        clash = (await db.execute(
            select(func.count(Device.id)).where(Device.lot_id == lid, Device.sub_lot_number == new_sub,
                                                Device.is_trashed == False)  # noqa: E712
        )).scalar()
        if clash:
            return JSONResponse({"ok": False, "error": f"This lot already has a Sub-Lot {new_sub}. "
                                 "Choose a different Sub-Lot Number."}, status_code=400)

    # Any database error is reported in the popup (and logged) instead of a
    # bare 500, so a failure on one deployment can be diagnosed from the UI.
    try:
        result = await db.execute(
            update(Device).where(*group)
            .values(sub_lot_number=new_sub, assigned_to_user_id=assign_uid)
        )
        if renamed:
            price = (await db.execute(
                select(AsIsLotPrice).where(AsIsLotPrice.lot_id == lid, AsIsLotPrice.sub_lot_number == old_sub)
            )).scalar_one_or_none()
            if price:
                stale_target = (await db.execute(
                    select(AsIsLotPrice).where(AsIsLotPrice.lot_id == lid, AsIsLotPrice.sub_lot_number == new_sub)
                )).scalar_one_or_none()
                if stale_target:  # left over from a lot opened earlier under that number
                    await db.delete(stale_target)
                    await db.flush()
                price.sub_lot_number = new_sub

        await audit(db, user=current_user, action="AS_IS_LOT_EDITED",
                    table_name="devices", record_id=str(lot_id),  # VARCHAR(50); Sub-Lot in values
                    old_value={"sub_lot_number": old_sub,
                               "assigned_to_user_id": {str(u) if u else None: c for u, c in before}},
                    new_value={"sub_lot_number": new_sub,
                               "assigned_to_user_id": str(assign_uid) if assign_uid else None,
                               "tags_updated": result.rowcount},
                    request=request)
        await db.commit()
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        import logging
        logging.getLogger(__name__).exception("As-Is lot edit failed for %s / %s", lot_id, old_sub)
        msg = str(getattr(exc, "orig", exc)).strip().splitlines()[0][:300] if str(exc) else exc.__class__.__name__
        return JSONResponse({"ok": False, "error": f"Could not save: {msg}"}, status_code=500)
    return JSONResponse({"ok": True, "tags_updated": result.rowcount, "sub_lot_number": new_sub})


@router.post("/sales/ready/as-is-lot/open")
async def open_as_is_lot(
    request: Request,
    lot_id: str = Form(...),
    sub_lot_number: str = Form(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
):
    """Ready to Sale As-Is Lot table's Open Tag action — releases every device
    sharing this (Lot, Sub-Lot) pair back into the plain Tag Table by clearing
    Device.sub_lot_number. Cleared for the WHOLE sub-lot group regardless of
    current_stage (not just ready_to_sale), same scope as
    set_as_is_lot_price's bulk write, so nothing is left half-released."""
    try:
        lid = _uuid.UUID(lot_id)
    except ValueError:
        return JSONResponse({"ok": False, "error": "Invalid lot"}, status_code=400)
    sub_lot = sub_lot_number.strip()
    if not sub_lot:
        return JSONResponse({"ok": False, "error": "Missing Sub-Lot Number"}, status_code=400)

    result = await db.execute(
        update(Device).where(Device.lot_id == lid, Device.sub_lot_number == sub_lot,
                              Device.is_trashed == False)
        .values(sub_lot_number=None)
    )
    if not result.rowcount:
        return JSONResponse({"ok": False, "error": "No tags found for this Sub-Lot"}, status_code=404)

    # The lot no longer exists as a lot, so its price override goes with it —
    # otherwise a later sub-lot reusing this number would inherit a stale price.
    stale = (await db.execute(
        select(AsIsLotPrice).where(AsIsLotPrice.lot_id == lid,
                                   AsIsLotPrice.sub_lot_number == sub_lot)
    )).scalar_one_or_none()
    if stale:
        await db.delete(stale)

    await audit(db, user=current_user, action="AS_IS_LOT_OPENED",
                table_name="devices", record_id=str(lot_id),  # VARCHAR(50); Sub-Lot in values
                old_value={"sub_lot_number": sub_lot},
                new_value={"sub_lot_number": None, "tags_released": result.rowcount},
                request=request)
    await db.commit()
    return JSONResponse({"ok": True, "tags_released": result.rowcount})


@router.post("/sales/ready/set-price")
async def set_ready_tag_price(
    request: Request,
    barcode: str = Form(...),
    min_selling_price: str = Form(""),
    max_selling_price: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
):
    """Ready to Sale Tag table's Set price modal — writes Min/Max Selling
    Price on a single Tag Number."""
    if not _role_can_set_price(current_user):
        return JSONResponse({"ok": False, "error": "Your role cannot set prices"}, status_code=403)
    device = (await db.execute(select(Device).where(Device.barcode == barcode))).scalar_one_or_none()
    if not device:
        return JSONResponse({"ok": False, "error": "Tag Number not found"}, status_code=404)
    try:
        min_val = Decimal(min_selling_price) if min_selling_price.strip() else None
        max_val = Decimal(max_selling_price) if max_selling_price.strip() else None
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid price"}, status_code=400)

    old_value = {
        "min_selling_price": str(device.min_selling_price) if device.min_selling_price is not None else None,
        "max_selling_price": str(device.max_selling_price) if device.max_selling_price is not None else None,
    }
    device.min_selling_price = min_val
    device.max_selling_price = max_val
    await audit(db, user=current_user, action="TAG_PRICE_SET",
                table_name="devices", record_id=str(device.id),
                old_value=old_value,
                new_value={"min_selling_price": str(min_val) if min_val is not None else None,
                           "max_selling_price": str(max_val) if max_val is not None else None},
                request=request)
    await db.commit()
    return JSONResponse({"ok": True})


@router.post("/sales/ready/bulk-set-price")
async def bulk_set_ready_tag_price(
    request: Request,
    barcodes: str = Form(...),
    min_selling_price: str = Form(""),
    max_selling_price: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
):
    """Ready to Sale Tag table's Bulk Set price modal — writes Min/Max Selling
    Price across every selected Tag Number at once, same one-write-across-many
    shape as the As-Is Lot Edit modal, just keyed by an explicit barcode list
    instead of (Lot, Sub-Lot)."""
    if not _role_can_set_price(current_user):
        return JSONResponse({"ok": False, "error": "Your role cannot set prices"}, status_code=403)
    bcs = [b.strip() for b in barcodes.split(",") if b.strip()]
    if not bcs:
        return JSONResponse({"ok": False, "error": "No tags selected"}, status_code=400)
    try:
        min_val = Decimal(min_selling_price) if min_selling_price.strip() else None
        max_val = Decimal(max_selling_price) if max_selling_price.strip() else None
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid price"}, status_code=400)

    result = await db.execute(
        update(Device).where(Device.barcode.in_(bcs))
        .values(min_selling_price=min_val, max_selling_price=max_val)
    )
    await audit(db, user=current_user, action="TAG_PRICE_BULK_SET",
                table_name="devices", record_id=f"bulk:{len(bcs)}_tags",
                new_value={"min_selling_price": str(min_val) if min_val is not None else None,
                           "max_selling_price": str(max_val) if max_val is not None else None,
                           "tags_updated": result.rowcount},
                request=request)
    await db.commit()
    return JSONResponse({"ok": True, "updated": result.rowcount})


@router.post("/sales/ready/upload-tags")
async def upload_ready_tags(
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(ready_allowed),
):
    """Bulk Upload Tags on Ready to Sale — reads a single-column CSV of tag
    numbers and reports back which can be sold (any stage, same entity as the
    user), so the page can tick them. Read-only: changes nothing."""
    content = await file.read()
    text_data = decode_csv_bytes(content)
    reader = csv.DictReader(io.StringIO(text_data))

    # Accept `tag_number`/`barcode`, any casing, plus the same "Tag No" /
    # "Tag Number" aliases the IQC bulk upload already accepts
    # (routers/bulk_upload.py _TAG_HEADER_ALIASES) — this app's own CSV
    # exports elsewhere (Transfers, WorkID Status) use "Tag Number" as the
    # header, and re-uploading one of those here used to fail with "CSV must
    # have a 'tag_number' column header" even though the column was right
    # there, just spelled with a space instead of an underscore.
    field_map = {(f or "").strip().lower(): f for f in (reader.fieldnames or [])}
    key = (field_map.get("tag_number") or field_map.get("barcode")
           or field_map.get("tag number") or field_map.get("tag no"))
    if not key:
        return JSONResponse(
            {"error": "CSV must have a 'tag_number' (or 'barcode'/'Tag No'/'Tag Number') column header"},
            status_code=400,
        )

    tags, errors = [], []
    seen = set()
    for i, row in enumerate(reader, start=2):
        tag = (row.get(key) or "").strip()
        if not tag:
            errors.append(f"Row {i}: tag_number is empty")
            continue
        if tag in seen:
            continue
        seen.add(tag)
        tags.append(tag)

    if not tags:
        return JSONResponse({"found": [], "not_found": [], "not_ready": [], "errors": errors})

    # Matched case-insensitively — same fix as /devices' own bulk tag upload
    # (routers/devices.py): tag numbers get typed into spreadsheets by hand
    # and come back lowercase, while the stored barcode is often upper (or
    # vice versa — this codebase's barcodes are inconsistently cased). An
    # exact IN() reported every one of those as "not found" against a tag
    # that plainly exists and is sitting in Ready to Sale.
    rows = []
    for part in _chunks([t.upper() for t in tags]):
        rows.extend((await db.execute(
            select(Device).where(func.upper(Device.barcode).in_(part))
        )).scalars().all())
    by_upper = {}
    for d in rows:
        by_upper.setdefault((d.barcode or "").upper(), []).append(d)

    # Mark-sold rules (2026-10-19): a tag of ANY stage can be selected and
    # sold from here. Only two checks — (1) the tag must exist, (2) its
    # entity must match the current user's entity (a user with no entity
    # set gets every tag as Incorrect Entity). Each failing group comes back
    # as downloadable rows in DETAIL_HEADER's columns.
    # Any of the user's entities counts (Primary + Additional, 2026-11-17).
    _mine = {e.strip().lower() for e in _user_entities(current_user)}
    user_entity = ", ".join(_user_entities(current_user))

    def detail_row(d):
        stage = getattr(d.current_stage, "value", d.current_stage)
        storage = storage_display(d)
        return [d.barcode or "", d.entity or "", d.serial_no or "", d.brand or "", d.model or "",
                f"{d.ram_gb} GB" if d.ram_gb else "", storage,
                getattr(d.grade, "value", d.grade) or "",
                STAGE_LABELS.get(d.current_stage, stage) if d.current_stage else ""]

    found, not_found, incorrect_entity = [], [], []
    detail = {"not_found": [], "incorrect_entity": []}
    for tag in tags:
        matches = by_upper.get(tag.upper())
        if not matches:
            not_found.append(tag)
            detail["not_found"].append([tag] + [""] * (len(DETAIL_HEADER) - 1))
            continue
        for d in matches:
            # Echo the barcode as STORED — the page ticks rows by exact string.
            if not _mine or (d.entity or "").strip().lower() not in _mine:
                incorrect_entity.append(d.barcode)
                detail["incorrect_entity"].append(detail_row(d))
            else:
                found.append(d.barcode)

    return JSONResponse({"found": found, "not_found": not_found,
                         "incorrect_entity": incorrect_entity, "errors": errors,
                         "user_entity": user_entity,
                         "header": DETAIL_HEADER,
                         "file_rows": {k: v for k, v in detail.items() if v}})


DETAIL_HEADER = ["Barcode", "Entity", "Serial", "Make", "Model", "RAM", "Storage", "Grade", "Current Stage"]


_IN_CHUNK = 5000


def _chunks(seq, size: int = _IN_CHUNK):
    """Split a long list for IN() lookups. Postgres/asyncpg refuse a single
    statement with more than 32,767 bind parameters, so a sale or upload of
    tens of thousands of tags would fail outright as one IN(); batches of
    5,000 keep any size working (2026-10-19 — no cap on bulk sale size)."""
    seq = list(seq)
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


def _unit_stock_price(device, lot) -> float:
    """Device unit cost — device-level price if set, else avg lot cost (same
    logic as the Ready-to-Sale Unit Cost column)."""
    if device is not None and device.device_price:
        return float(device.device_price)
    if lot is not None and lot.qty:
        return float(lot.buying_price or 0) / lot.qty
    return 0.0


async def block_id_by_sale_number(db: AsyncSession, sale_numbers) -> dict:
    """{sale_number: Block ID} for sales recorded through a block's Sell
    button. Selling closes each sold BlockRecordItem with notes =
    SOLD_NOTE_PREFIX + sale number (see create_sale), which is the link."""
    notes = [SOLD_NOTE_PREFIX + n for n in sale_numbers if n]
    if not notes:
        return {}
    rows = (await db.execute(
        select(BlockRecordItem.notes, BlockRecord.block_id)
        .join(BlockRecord, BlockRecordItem.block_record_id == BlockRecord.id)
        .where(BlockRecordItem.notes.in_(notes))
    )).all()
    return {n[len(SOLD_NOTE_PREFIX):]: b for n, b in rows}


async def _block_sale_context(db: AsyncSession, block_record_id: str):
    """(BlockRecord, {device_id: still-blocked BlockRecordItem}) for a block
    being sold from Block Tags, or (None, {}) when the id is blank/unknown."""
    try:
        rid = _uuid.UUID((block_record_id or "").strip())
    except ValueError:
        return None, {}
    rec = (await db.execute(select(BlockRecord).where(BlockRecord.id == rid))).scalar_one_or_none()
    if not rec:
        return None, {}
    items = (await db.execute(
        select(BlockRecordItem)
        .where(BlockRecordItem.block_record_id == rid, BlockRecordItem.status == BlockItemStatus.blocked)
        .order_by(BlockRecordItem.barcode)
    )).scalars().all()
    return rec, {it.device_id: it for it in items}


def _parse_price_groups(raw: str):
    """Validate the New Sale form's `price_groups` JSON.

    Returns {barcode: per-unit Decimal price} in tag order, or an error string.
    A tag may appear in only one group (it would otherwise be sold twice at two
    prices), every group needs at least one tag and a valid non-negative price."""
    import json
    try:
        groups = json.loads(raw)
    except ValueError:
        return "Invalid price groups — please reload the page and try again"
    if not isinstance(groups, list) or not groups:
        return "Add at least one tag group with a price"
    out: dict = {}
    for n, g in enumerate(groups, 1):
        if not isinstance(g, dict):
            return f"Group {n} is invalid"
        tags = [t.strip() for t in str(g.get("barcodes", "")).split(",") if t.strip()]
        if not tags:
            return f"Group {n} has no tag numbers"
        try:
            price = Decimal(str(g.get("price", "")).strip())
        except Exception:
            return f"Group {n} has an invalid price"
        if price < 0:
            return f"Group {n} has a negative price"
        for t in tags:
            if t in out:
                return f"Tag {t} appears in more than one group"
            out[t] = price
    return out


# Pages a New Sale / New Tag Sale "Cancel" may return to (2026-10-27): the
# page the sale was started from. Fixed list, so it can never send a user to
# an arbitrary URL.
_SALE_BACK_PAGES = ("/sales/ready", "/sales/lots")


def _sale_back(value) -> str | None:
    v = (value or "").strip()
    return v if v in _SALE_BACK_PAGES else None


async def _stored_tags(db, codes) -> dict:
    """{typed tag: tag as saved} — capitals ignored, like the other pages
    (2026-12-29, Pankaj: 4366030326L0040 showed "not found" here only). The
    exact spelling wins; the same tag saved twice with different capitals ->
    the live, unsold one. A tag that doesn't exist is left as typed."""
    exact = set()
    for part in _chunks(codes):
        exact.update((await db.execute(select(Device.barcode).where(Device.barcode.in_(part)))).scalars().all())
    missing = list({c.upper() for c in codes if c not in exact})
    alt = {}
    for part in _chunks(missing):
        rows = (await db.execute(
            select(Device.barcode, Device.is_trashed, Device.current_stage)
            .where(func.upper(Device.barcode).in_(part)).order_by(Device.created_at))).all()
        for bc, _t, _s in sorted(rows, key=lambda r: (bool(r[1]), r[2] == DeviceStage.sold)):
            alt.setdefault(bc.upper(), bc)
    return {c: c if c in exact else alt.get(c.upper(), c) for c in codes}


async def _billing_companies(db, user):
    """Billing From on New Sale / New Tag Sale (2026-11-28, Pankaj): the active
    companies of the seller's entities (all active ones if none match), and the
    default — the company of the user's Primary entity."""
    rows = (await db.execute(
        select(Company).where(Company.is_active == True).order_by(Company.created_at)
    )).scalars().all()
    ents = [e.strip().lower() for e in _user_entities(user)]
    mine = [c for c in rows if (c.company_entity or "").strip().lower() in ents]
    rows = mine or list(rows)
    default = None
    for e in ents:   # Primary entity first, then the Additional ones
        default = next((c for c in rows if (c.company_entity or "").strip().lower() == e), None)
        if default:
            break
    default = default or (rows[0] if rows else None)
    return ([{"id": str(c.id), "name": c.company_name, "entity": c.company_entity or "",
              "gstin": c.company_gstin or "", "address": c.company_address or "",
              "state": c.company_state or "", "email": c.company_email or ""} for c in rows],
            str(default.id) if default else "")


async def _sale_new_response(request: Request, barcode: str, barcodes: str, qty: int,
                             embed: int, db: AsyncSession, current_user: User,
                             template: str = "sales/new.html", block: dict | None = None,
                             error: str | None = None, back: str | None = None):
    """Shared by GET /sales/new (a single Sell link, or a small ?barcodes=
    list — still fine in a query string) and POST /sales/new (Multi-Sell
    with a large selection, which a GET would otherwise cram into the URL
    and risk a 414 Request-URI Too Large from the web server/proxy)."""
    # A sale is entering its price: needs Pricing Add on Ready to Sale (2026-11-03).
    from utils.price_export import price_add_block
    _blk = price_add_block(current_user, "sales", back if (back or "").startswith("/") else "/sales/ready")
    if _blk is not None:
        return _blk
    device = None; lot = None; stage_error = None; approved_qty = None
    stock_price = None; prefill_barcode = None; prefill_qty = None; multi_count = 0

    # ── Multi-sell prefill: comma-separated tag list (barcodes=A,B&qty=N) ──
    if barcodes:
        codes, seen = [], set()
        for c in barcodes.split(","):
            c = c.strip()
            if c and c not in seen:
                seen.add(c); codes.append(c)
        codes = list(dict.fromkeys((await _stored_tags(db, codes)).values()))
        if codes:
            prefill_barcode = ",".join(codes)
            prefill_qty = qty or len(codes)
            multi_count = len(codes)
            rows = []
            for part in _chunks(codes):
                rows.extend((await db.execute(
                    select(Device, Lot).outerjoin(Lot, Device.lot_id == Lot.id)
                    .where(Device.barcode.in_(part))
                )).all())
            stock_price = sum(_unit_stock_price(d, l) for d, l in rows)
            if rows:
                device, lot = rows[0]  # representative device for the info alert
    elif barcode:
        barcode = (await _stored_tags(db, [barcode.strip()]))[barcode.strip()]
        result = await db.execute(select(Device).where(Device.barcode == barcode))
        device = result.scalar_one_or_none()
        if device:
            lot_result = await db.execute(select(Lot).where(Lot.id == device.lot_id))
            lot = lot_result.scalar_one_or_none()
            # Any stage may be sold (2026-10-19); warn only on the entity rule
            # create_sale enforces — tag entity must match the seller's.
            u_ents = _user_entities(current_user)   # Primary + Additional (2026-11-17)
            d_ent = (device.entity or "").strip()
            if not u_ents:
                stage_error = "Your user profile has no entity set, so you can't sell tags."
            elif d_ent.lower() not in {e.lower() for e in u_ents}:
                stage_error = (f"Incorrect entity — this tag belongs to '{d_ent or 'no entity'}', "
                               f"your {'entities are' if len(u_ents) > 1 else 'entity is'} '{', '.join(u_ents)}'.")
            # Prefill qty from the latest approved telecaller dispatch request
            appr = (await db.execute(
                select(TelecallerDispatchRequest)
                .where(TelecallerDispatchRequest.device_id == device.id,
                       TelecallerDispatchRequest.status == "approved")
                .order_by(TelecallerDispatchRequest.approved_at.desc())
            )).scalars().first()
            if appr:
                approved_qty = appr.qty_requested
            stock_price = _unit_stock_price(device, lot)
    next_num = await _next_sale_number(db)
    _bc, _bd = await _billing_companies(db, current_user)
    from utils.sales_person import sales_person_options, sales_person_user_options, internal_buyer_options
    return templates.TemplateResponse(template, {
        "request": request, "device": device, "lot": lot,
        "sales_person_options": await sales_person_options(db),
        "sales_person_users": await sales_person_user_options(db),
        "internal_buyers": await internal_buyer_options(db),
        "next_sale_number": next_num, "current_user": current_user,
        "error": stage_error, "approved_qty": approved_qty,
        "stock_price": stock_price, "prefill_barcode": prefill_barcode,
        "prefill_qty": prefill_qty, "multi_count": multi_count,
        "embed": bool(embed), "today": app_today().isoformat(),
        "block": block, "back_url": _sale_back(back),
        "billing_companies": _bc, "billing_default": _bd,
        "dispatch_locations": await __import__("services.dispatch", fromlist=["active_locations"]).active_locations(db),
    } | ({"error": error} if error else {}))


@router.get("/sales/new", response_class=HTMLResponse)
async def sale_new_form(request: Request, barcode: str = None,
                        barcodes: str = None, qty: int = None,
                        embed: int = 0, back: str = None,
                        db: AsyncSession = Depends(get_db),
                        current_user: User = Depends(allowed)):
    return await _sale_new_response(request, barcode, barcodes, qty, embed, db, current_user, back=back)


# No cap on how many tags New Tag Sale can look up (2026-10-19, was 10,000);
# lookups run in _IN_CHUNK-sized batches instead — see _chunks().


@router.post("/sales/new-tag-sale/tag-info")
async def sale_new_tag_info(barcodes: str = Form(""),
                            db: AsyncSession = Depends(get_db),
                            current_user: User = Depends(allowed)):
    """Model / category / stage for the tags typed or scanned on New Tag Sale, so its
    per-tag price table can label each row and apply a price to a category.
    Category is the Ready to Sale page's definition (device type, else sub-
    category). Tags the DB does not know come back with found=false; the sale
    itself is still validated server-side on submit."""
    codes, seen = [], set()
    for c in barcodes.split(","):
        c = c.strip()
        if c and c not in seen:
            seen.add(c); codes.append(c)
    rows = {}
    for part in _chunks(codes):
        for d in (await db.execute(select(Device).where(Device.barcode.in_(part)))).scalars().all():
            rows[d.barcode] = d
    missing = [c for c in codes if c not in rows]
    if missing:      # saved with other capitals?
        stored = {c: b for c, b in (await _stored_tags(db, missing)).items() if b != c}
        for part in _chunks(list(set(stored.values()))):
            for d in (await db.execute(select(Device).where(Device.barcode.in_(part)))).scalars().all():
                rows.update({c: d for c, b in stored.items() if b == d.barcode})
    out = []
    for c in codes:
        d = rows.get(c)
        if not d:
            out.append({"barcode": c, "found": False, "category": "—", "model": "", "stage": ""})
            continue
        out.append({
            "barcode": c, "found": True,
            "category": d.device_type or d.sub_category or "—",
            "model": " ".join(x for x in (d.brand, d.model) if x),
            "stage": getattr(d.current_stage, "value", d.current_stage) or "",
        })
    return JSONResponse({"tags": out})


# ── New Tag Sale — the per-tag-price sale page, a separate page so the original
# New Sale above stays exactly as it was. Same prefill + same POST /sales/new
# create logic (the form posts sale_page=tag so a failure re-renders THIS page).
@router.get("/sales/new-tag-sale", response_class=HTMLResponse)
async def sale_new_tag_form(request: Request, barcode: str = None,
                            barcodes: str = None, qty: int = None, back: str = None,
                            db: AsyncSession = Depends(get_db),
                            current_user: User = Depends(allowed)):
    return await _sale_new_response(request, barcode, barcodes, qty, 0, db, current_user,
                                    template="sales/new_tag_sale.html", back=back)


@router.post("/sales/new-tag-sale/prefill", response_class=HTMLResponse)
async def sale_new_tag_form_prefill(request: Request, barcode: str = Form(default=None),
                                    barcodes: str = Form(default=None), qty: int = Form(default=None),
                                    back: str = Form(default=""),
                                    db: AsyncSession = Depends(get_db),
                                    current_user: User = Depends(allowed)):
    """POST twin of GET /sales/new-tag-sale for a large tag selection (a bulk sale
    can be thousands of tags; a query string could not carry them)."""
    return await _sale_new_response(request, barcode, barcodes, qty, 0, db, current_user,
                                    template="sales/new_tag_sale.html", back=back)


@router.post("/sales/new/prefill", response_class=HTMLResponse)
async def sale_new_form_prefill(request: Request, barcode: str = Form(default=None),
                                barcodes: str = Form(default=None), qty: int = Form(default=None),
                                embed: int = Form(default=0), back: str = Form(default=""),
                                db: AsyncSession = Depends(get_db),
                                current_user: User = Depends(allowed)):
    """POST twin of GET /sales/new, for Multi-Sell's (potentially large)
    selected-tag list — a GET with hundreds of barcodes crammed into the
    query string can trip a web server/proxy's max URI length (414 Request-
    URI Too Large); a POST body has no such limit. Renders the exact same
    prefilled New Sale page."""
    return await _sale_new_response(request, barcode, barcodes, qty, embed, db, current_user, back=back)


@router.post("/sales/new/block", response_class=HTMLResponse)
async def sale_new_from_block(request: Request, block_record_id: str = Form(""),
                              db: AsyncSession = Depends(get_db),
                              current_user: User = Depends(allowed),
                              _perm: User = Depends(require_module_perm("sales", "add"))):
    """Block Tags "Sell": the New Sale page prefilled with every still-blocked
    tag of one block — no cap — same page and same submit as As-Is Lot "Sell"
    on Ready for Sale. The block id travels with the form, so create_sale lets
    these tags through the Block Tags hold and closes it on each one sold."""
    rec, items = await _block_sale_context(db, block_record_id)
    if not rec:
        return await _sale_new_response(request, None, None, None, 0, db, current_user,
                                        error="Block not found — reload Block Tags and try again.")
    codes = [it.barcode for it in sorted(items.values(), key=lambda i: i.barcode)]
    block = {"id": str(rec.id), "block_id": rec.block_id, "count": len(codes)}
    if not codes:
        return await _sale_new_response(request, None, None, None, 0, db, current_user, block=block,
                                        error=f"Block {rec.block_id} has no blocked tags left to sell.")
    return await _sale_new_response(request, None, ",".join(codes), len(codes), 0, db,
                                    current_user, block=block)


async def _adapter_values(included, qty, unit, total):
    """(qty, unit price, total) as Decimals for the sale's adapters, or
    (error text, None, None). No adapters -> (0, None, None)."""
    from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
    if (included or "").strip().lower() not in ("yes", "1", "true", "on"):
        return 0, None, None
    try:
        q = int(Decimal((qty or "").strip() or "0"))
    except (InvalidOperation, ValueError):
        return "Adapter Quantity must be a whole number", None, None
    if q <= 0:
        return "Enter the Adapter Quantity (1 or more)", None, None
    def dec(v):
        v = (v or "").replace(",", "").strip()
        if not v:
            return None
        try:
            d = Decimal(v)
        except InvalidOperation:
            return "bad"
        return d
    u, t = dec(unit), dec(total)
    if u == "bad" or t == "bad" or (u is not None and u < 0) or (t is not None and t < 0):
        return "Adapter prices must be numbers of 0 or more", None, None
    cent = Decimal("0.01")
    if u is not None:
        u = u.quantize(cent, ROUND_HALF_UP)
        t = (u * q).quantize(cent, ROUND_HALF_UP)
    elif t is not None:
        t = t.quantize(cent, ROUND_HALF_UP)
        u = (t / q).quantize(cent, ROUND_HALF_UP)
    else:
        return "Enter the Adapter Unit Price or Adapter Total Price", None, None
    return q, u, t


@router.post("/sales/new")
async def create_sale(
    request: Request,
    background_tasks: BackgroundTasks,
    barcode: str = Form(""),
    sale_price: str = Form(""),
    price_groups: str = Form(""),
    sale_page: str = Form(""),
    customer_name: str = Form(""),
    sales_person: str = Form(""),
    sales_person_username: str = Form(""),
    customer_phone: str = Form(""),
    customer_state: str = Form(default=None),
    customer_address: str = Form(""),
    invoice_no: str = Form(""),
    payment_mode: str = Form("cash"),
    notes: str = Form(""),
    qty: int = Form(1),
    invoice_file_path: str = Form(""),
    warranty_type: str = Form("none"),
    sale_date: str = Form(""),
    block_record_id: str = Form(""),
    billing_company_id: str = Form(""),
    dispatch_location_id: str = Form(""),     # Dispatch From (2026-12-10)
    ship_to_different: str = Form(""),        # Ship To (2026-12-10)
    ship_address: str = Form(""),
    ship_city: str = Form(""),
    ship_state: str = Form(""),
    back: str = Form(""),
    adapter_included: str = Form("no"),
    adapter_qty: str = Form(""),
    adapter_unit_price: str = Form(""),
    adapter_total: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
    _perm: User = Depends(require_module_perm("sales", "add")),
):
    # The Ready to Sale page posts this form over AJAX so a bulk sale never leaves
    # the page. Those callers get JSON — including the real failure text, which an
    # embedded page could only render into a frame the user then had to read.
    # Ordinary form posts are unaffected and still redirect/render as before.
    xhr = request.headers.get("x-requested-with", "").lower() == "xmlhttprequest"
    # Sales Person: the picked user (name + username), else old typed text.
    from utils.sales_person import resolve_sales_person, sales_person_user_options, internal_buyer_options
    sp_name, sp_username = await resolve_sales_person(db, sales_person_username, sales_person)

    # Sold from Block Tags "Sell": tags still blocked under THIS block may be
    # sold despite the hold (selling them is the point of the block); every
    # other blocked tag is still refused as before.
    block_rec, block_items = await _block_sale_context(db, block_record_id)
    block_ctx = ({"id": str(block_rec.id), "block_id": block_rec.block_id, "count": len(block_items)}
                 if block_rec else None)

    async def _fail(message: str, device=None, lot=None, status: int = 400):
        _bc, _bd = await _billing_companies(db, current_user)
        if xhr:
            return JSONResponse({"ok": False, "error": message}, status_code=status)
        if block_ctx:
            # Keep the block's tags on the form after an error.
            return await _sale_new_response(request, None, barcode, None, 0, db, current_user,
                                            block=block_ctx, error=message)
        return templates.TemplateResponse(
            "sales/new_tag_sale.html" if sale_page == "tag" else "sales/new.html", {
            "request": request, "device": device, "lot": lot,
            "next_sale_number": await _next_sale_number(db),
            "current_user": current_user, "error": message,
            "today": app_today().isoformat(),
            "sales_person_users": await sales_person_user_options(db),
            "internal_buyers": await internal_buyer_options(db),
            # New Tag Sale keeps the tags on the form after an error: re-picking
            # thousands of tags would be a punishing way to report "no price".
            "prefill_barcode": (barcode or None) if sale_page == "tag" else None,
            "back_url": _sale_back(back),
            "billing_companies": _bc, "billing_default": billing_company_id or _bd,
            "dispatch_locations": await __import__("services.dispatch", fromlist=["active_locations"]).active_locations(db),
            "dispatch_selected": dispatch_location_id,
        })

    # ── Multi-sale support: barcode field may be a comma-separated tag list ──
    # One invoice can carry several price groups (different categories, or the
    # same category at different prices): `price_groups` is a JSON list of
    # {"barcodes": "A,B", "price": "<per-unit>"} and gives each tag its own
    # price. Every other field (invoice, customer, state, ...) is shared. Without
    # it the form behaves exactly as before: one price for every tag.
    price_by_code = {}
    if price_groups.strip():
        parsed = _parse_price_groups(price_groups)
        if isinstance(parsed, str):
            return await _fail(parsed)
        price_by_code = parsed
        codes = list(price_by_code)
    else:
        codes, _seen = [], set()
        for c in barcode.split(","):
            c = c.strip()
            if c and c not in _seen:
                _seen.add(c); codes.append(c)
    # Typed capitals don't matter: carry on with each tag as it is saved.
    _stored = await _stored_tags(db, codes)
    if price_by_code:
        _typed, price_by_code = price_by_code, {}
        for c, p in _typed.items():
            price_by_code.setdefault(_stored[c], p)
    codes = list(dict.fromkeys(_stored.values()))
    is_multi = len(codes) > 1

    if qty > 1 and not is_multi and not price_by_code:
        notes = f"[Qty:{qty}] {notes}".strip()

    if price_by_code:
        price = None      # per-tag from price_by_code
    else:
        try:
            price = Decimal(sale_price)  # per-unit price (form divides Total ÷ Qty)
        except Exception:
            return await _fail("Invalid sale price — please enter a valid number")

    # warranty_type is submitted as whatever raw label the admin has
    # configured in Master Data (sale_warranty_type) — "30 Days", "60 Days",
    # "6 Months", ... — not a fixed slug, so it's parsed generically rather
    # than checked against a hardcoded list (which silently defaulted every
    # sale, single or bulk, to No Warranty regardless of what was picked,
    # since e.g. "30 Days" never equals "30_days").
    wtype, warranty_days_selected = parse_warranty_duration(warranty_type)
    wtype = wtype or "none"

    # Sale Date defaults to now; a selected date keeps the current time-of-day
    # so ordering within a day and warranty-expiry math both still make sense
    # for a backdated entry.
    now_dt = app_now()
    resolved_sold_at = now_dt
    if sale_date:
        try:
            resolved_sold_at = datetime.combine(
                datetime.strptime(sale_date, "%Y-%m-%d").date(), now_dt.time())
        except ValueError:
            pass

    # ── Resolve the whole batch up front (set-based, not per device) ──────────
    # This loop used to issue ~10 sequential round trips PER DEVICE. Against a
    # database in another region that made a 600-tag bulk sale ~6,000 serial
    # round trips and it never finished inside a request timeout. Everything the
    # loop needs is now fetched in a fixed handful of queries regardless of size.
    devices_by_code = {}
    for part in _chunks(codes):
        for d in (await db.execute(select(Device).where(Device.barcode.in_(part)))).scalars().all():
            devices_by_code[d.barcode] = d
    found = [devices_by_code[c] for c in codes if c in devices_by_code]

    # Costing rows for below-cost warnings (2 queries for the whole batch).
    costings = await get_or_create_costings(found, db)

    # ── Selling company per device, resolved once for the whole batch ────────
    # Matches each device's entity (Deshwal / OxyPC Computers / Renew
    # Circuits / ...) to the Company Setting row tagged with that same
    # entity. Falls back to the oldest active company (same rule
    # get_company_settings already used everywhere) when a device's entity
    # has no matching company row, so a sale is never blocked for missing
    # company setup — it just prints with the same default as before this
    # change until an admin adds that entity's company.
    active_companies = (await db.execute(
        select(Company).where(Company.is_active == True).order_by(Company.created_at)
    )).scalars().all()
    company_by_entity = {}
    for c in active_companies:
        company_by_entity.setdefault(c.company_entity, c)
    fallback_company = active_companies[0] if active_companies else None
    # Billing From (2026-11-28, Pankaj): the company picked on the form bills
    # every tag of this sale, whatever entity the tag belongs to, and the tag's
    # entity becomes the Billing From entity (2026-12-29, Pankaj). Internal
    # Only tags keep theirs until the ReGRN.
    # Callers that send no Billing From keep the per-tag-entity company.
    billing_company = None
    if (billing_company_id or "").strip():
        billing_company = next((c for c in active_companies if str(c.id) == billing_company_id.strip()), None)
        if billing_company is None:
            return await _fail("Billing From company not found or inactive — pick another one.")

    def _company_snapshot_fields(company):
        if not company:
            return {"company_id": None, "company_name": None, "company_address": None,
                    "company_gstin": None, "company_state": None, "company_state_code": None,
                    "company_phone": None, "company_email": None}
        return {
            "company_id": company.id, "company_name": company.company_name,
            "company_address": company.company_address, "company_gstin": company.company_gstin,
            "company_state": company.company_state, "company_state_code": company.company_state_code,
            "company_phone": company.company_phone, "company_email": company.company_email,
        }

    # Open stage movements to close, keyed by device — one query, not one each.
    open_moves = {}
    for part in _chunks([d.id for d in found]):
        for mv in (await db.execute(
            select(StageMovement)
            .where(StageMovement.device_id.in_(part),
                   StageMovement.exited_at == None)
            .order_by(StageMovement.moved_at.desc())
        )).scalars().all():
            # Keep the newest per (device, to_stage); ordering above is desc.
            open_moves.setdefault((mv.device_id, mv.to_stage), mv)

    # Sale numbers: drawn in one call instead of one nextval per device. Count is
    # the devices that will ACTUALLY sell, not the tags submitted — drawing per
    # submitted tag would burn a number for every skipped tag and leave holes in
    # the SALE- sequence. validate_sale_allowed is pure in-memory, so this
    # pre-pass costs no queries and keeps eligibility defined in one place.
    # Sale rules (2026-10-19): ANY stage may be sold; the one rule is that
    # the tag's entity must match the seller's own entity (User.entity). A
    # user with no entity on their profile can't sell — every tag counts as
    # Incorrect Entity until an admin sets one. Block Tags hold still applies
    # (waived for the block's own tags when sold from that block).
    # Any of the seller's entities counts (Primary + Additional, 2026-11-17).
    _ents = _user_entities(current_user)
    _mine = {e.strip().lower() for e in _ents}
    user_entity = ", ".join(_ents)

    async def _check_sellable(d):
        dev_entity = (d.entity or "").strip()
        if not _mine or dev_entity.lower() not in _mine:
            raise HTTPException(status_code=403, detail=(
                f"Incorrect entity — tag {d.barcode} belongs to '{dev_entity or 'no entity'}'"
                + (f", your {'entities are' if len(_ents) > 1 else 'entity is'} '{user_entity}'." if user_entity
                   else "; your user profile has no entity set, so you can't sell tags.")))
        if d.id in block_items:
            return  # Block hold waived for this block's own tags.
        await validate_sale_allowed(d)

    # Internal Only (2026-11-18): inter-company sale — the tag is not marked
    # Sold and gets no warranty. A tag already sold internally by the entity
    # that still owns it (no ReGRN to the buyer since) is skipped.
    from utils.sales_person import INTERNAL_SALES_PERSON
    internal = (sp_name or "").strip() == INTERNAL_SALES_PERSON and not sp_username
    if internal:
        wtype, warranty_days_selected = "none", 0
    internal_done = set()
    if internal and found:
        _owner_co = {d.id: getattr(company_by_entity.get(d.entity, fallback_company), "id", None) for d in found}
        for did, cid in (await db.execute(
                select(Sale.device_id, Sale.company_id).where(
                    Sale.device_id.in_(list(_owner_co)), func.trim(Sale.sales_person) == INTERNAL_SALES_PERSON,
                    Sale.sales_person_username.is_(None)))).all():
            if cid and cid == _owner_co.get(did):
                internal_done.add(did)

    eligible = 0
    for d in found:
        if d.id in internal_done:
            continue   # skipped below — don't burn a SALE- number on it
        try:
            await _check_sellable(d)
            eligible += 1
        except HTTPException:
            pass
    if eligible:
        await ensure_sale_number_seq(db)
    sale_numbers = [
        f"SALE-{n:04d}" for n in (await db.execute(
            text("SELECT nextval('sale_number_seq') FROM generate_series(1, :n)"),
            {"n": eligible},
        )).scalars().all()
    ] if eligible else []

    sold, skipped, warn, events = [], [], None, []
    # Adapters (2026-12-01, Pankaj): worked out here, never trusted from the
    # browser — Unit Price x Qty = Total, or Total / Qty = Unit Price when only
    # the total was typed. Saved once, on the first tag of this sale.
    adp_qty, adp_unit, adp_total = await _adapter_values(adapter_included, adapter_qty, adapter_unit_price, adapter_total)
    if isinstance(adp_qty, str):
        return await _fail(adp_qty)
    _adapter_pending = adp_qty > 0
    from services.dispatch import dispatch_snapshot as _dsnap
    _dispatch = await _dsnap(db, dispatch_location_id)   # Dispatch From (2026-12-10)
    from services.ship_to import ship_fields as _shipf
    _ship = _shipf(ship_to_different, ship_address, ship_city, ship_state)   # Ship To (2026-12-10)

    _num_idx = 0
    # GRN Stocked keys on the tag's GRN number, which a sale never changes, so
    # all sold tags are remembered in ONE call after the loop — a savepoint per
    # tag flushed the whole session every time (a 6,000-tag sale took ~53 s).
    _grn_remember = []
    _to_showroom = []
    for code in codes:
        device = devices_by_code.get(code)
        if not device:
            if not is_multi:
                return await _fail(f"Device {code} not found")
            skipped.append(f"{code} (not found)")
            continue

        # ── Control Engine: sale block ────────────────────────────────────
        try:
            await _check_sellable(device)
        except HTTPException as e:
            if not is_multi:
                return await _fail(e.detail, device=device)
            # Say the real reason: "blocked" only for a Block Tags hold (2026-12-29).
            skipped.append(f"{code} (incorrect entity)" if str(e.detail).startswith("Incorrect entity")
                           else f"{code} (held in Block Tags)")
            continue

        if device.id in internal_done:
            msg = f"{code} already has an Internal Only sale from {device.entity} — ReGRN it to the buyer's GRN first"
            if not is_multi:
                return await _fail(msg, device=device)
            skipped.append(f"{code} (already sold internally)")
            continue

        # ── Cost Engine: below-cost warning (first one reported) ─────────
        price = price_by_code.get(code, price)
        w = below_cost_warning_for(costings.get(device.id), price)
        if w and not warn:
            warn = w

        sale_num = sale_numbers[_num_idx]
        _num_idx += 1
        sold_at = resolved_sold_at
        # Same shared parse as above — warranty_days_selected is the actual
        # day count for whatever Master Data label was picked (not limited to
        # the 3 legacy slugs compute_warranty_expiry's fixed map knows about).
        warranty_expires_at = (sold_at + timedelta(days=warranty_days_selected)
                               if warranty_days_selected else None)
        sale = Sale(
            sale_number=sale_num, device_id=device.id,
            sale_price=price,
            customer_name=customer_name or None, customer_phone=customer_phone or None,
            customer_state=customer_state or None, customer_address=customer_address or None,
            invoice_no=invoice_no or None, payment_mode=payment_mode,
            sold_by=current_user.username, sales_person=sp_name,
            sales_person_username=sp_username,
            notes=notes or None,
            invoice_file_path=invoice_file_path or None,
            sold_at=sold_at,
            warranty_type=wtype, warranty_days=warranty_days_selected,
            warranty_expires_at=warranty_expires_at,
            **_company_snapshot_fields(billing_company or company_by_entity.get(device.entity, fallback_company)),
            **_dispatch, **_ship,
        )
        if _adapter_pending:          # once per sale, on its first tag
            sale.adapter_qty, sale.adapter_unit_price, sale.adapter_total = adp_qty, adp_unit, adp_total
            _adapter_pending = False
        db.add(sale)

        prev = device.current_stage
        _ent_moved = {}
        if not internal:      # Internal Only: the tag stays in its stage (inter-company sale)
            prev_mv = open_moves.get((device.id, prev))
            if prev_mv:
                prev_mv.exited_at = app_now()
            device.current_stage = DeviceStage.sold
            _to_showroom.append(device)
            _new_ent = (getattr(billing_company, "company_entity", None) or "").strip()
            if _new_ent and _new_ent != (device.entity or ""):
                _ent_moved = {"entity": device.entity}
                device.entity = _new_ent
        device.updated_at    = app_now()
        # Sale's Invoice Number replaces the tag's Invoice Number (Pankaj,
        # 2026-10-21). The previous (purchase/GRN) invoice is kept in the
        # SALE_CREATED audit below; the tag keeps its GRN number.
        _sale_inv = (invoice_no or "").strip()
        _prev_inv = device.invoice_number
        if _sale_inv:
            _grn_remember.append(device.id)   # remembered in one go after the loop
            device.invoice_number = _sale_inv
        block_item = block_items.get(device.id)
        if block_item is not None:
            # Close the hold on this tag; the note links the sale to its block.
            device.is_blocked = False
            block_item.status = BlockItemStatus.released
            block_item.status_changed_by_user_id = current_user.id
            block_item.status_changed_at = datetime.utcnow()
            block_item.notes = SOLD_NOTE_PREFIX + sale_num
        if not internal:
            db.add(StageMovement(device_id=device.id, from_stage=prev, to_stage=DeviceStage.sold,
                                 moved_by=current_user.username, notes=f"Sold — {sale_num}"))

        await audit(db, user=current_user, action="SALE_CREATED",
                    table_name="sales", record_id=str(device.id),
                    old_value=(({"invoice_number": _prev_inv} if _sale_inv else {}) | _ent_moved) or None,
                    new_value={"sale_number": sale_num, "price": str(price),
                               **({"entity": device.entity} if _ent_moved else {}),
                               "below_cost": bool(w),
                               **({"invoice_number": _sale_inv} if _sale_inv else {}),
                               **({"block_id": block_rec.block_id} if block_item is not None else {}),
                               **({"internal_only": True, "stage_kept": prev.value if prev else None} if internal else {})},
                    notes=w, request=request)

        sold.append(sale_num)
        events.append({
            "sale_number": sale_num,
            "barcode": code,
            "price": str(price),
            "customer_name": customer_name or None,
            "sold_by": current_user.username,
            "internal_only": internal,
            "_source": "sales_html",
        })

    if not sold:
        return await _fail(
            "No sales recorded — " + ("; ".join(skipped) or "no valid tag numbers"))

    if _grn_remember:
        await _remember_grn_stock(db, _grn_remember)
    # A sold tag's location becomes the Showroom, wherever it was sold from
    # (2026-12-29, Pankaj). Internal Only tags keep stage and location.
    if _to_showroom:
        from routers.rentals import _back_to_showroom
        await _back_to_showroom(db, _to_showroom, current_user, "Sold — moved to Showroom")
    await db.commit()
    for payload in events:
        publish(EventType.SALE_COMPLETED, payload, background_tasks)

    if is_multi:
        redirect = f"/sales?success={len(sold)}+devices+sold" + ("+(Internal+Only+—+tags+stay+in+stock)" if internal else "")
    else:
        redirect = f"/sales?success=Sale+{sold[0]}+recorded" + ("+(Internal+Only+—+tag+stays+in+stock)" if internal else "")
    warn_parts = []
    if warn:
        warn_parts.append(warn)
    if skipped:
        warn_parts.append(f"{len(skipped)} skipped: " + ", ".join(skipped))
    if warn_parts:
        import urllib.parse
        redirect += f"&warning={urllib.parse.quote(' | '.join(warn_parts))}"
    if xhr:
        return JSONResponse({
            "ok": True, "sold": len(sold), "skipped": skipped,
            "warning": " | ".join(warn_parts) or None, "redirect": redirect,
        })
    return RedirectResponse(url=redirect, status_code=302)


MAX_SALES_DELETE = 2000


def _can_delete_sales(user: User) -> bool:
    # Admin-only on purpose: this permanently removes financial records, and the
    # Module Permission matrix defaults to "allow" for any role it has no row
    # for, so a matrix gate here would open it to far more roles than intended.
    return getattr(user.role, "value", user.role) == "admin"


@router.post("/sales/change-date")
async def change_sale_date(
    request: Request,
    sale_numbers: str = Form(""),
    sale_ids: str = Form(""),
    new_date: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Sales List's "Change Sale Date" (2026-10-21) — corrects the date of
    sales recorded on the wrong day. Same admin-only gate as Delete Selected
    (financial records). Time of day is kept; warranty expiry moves by the
    same number of days. Each sale is audited (SALE_DATE_CHANGED)."""
    from urllib.parse import quote
    from datetime import date as _date, datetime as _dt
    if not _can_delete_sales(current_user):
        raise HTTPException(status_code=403, detail="Only an admin can change sale dates.")
    try:
        target = _date.fromisoformat((new_date or "").strip())
    except ValueError:
        return RedirectResponse(url="/sales?error=" + quote("Pick a valid new sale date."), status_code=302)
    if target > app_now().date():
        return RedirectResponse(url="/sales?error=" + quote("The sale date can't be in the future."), status_code=302)
    # Rows ticked in the table (sale ids, across pages) plus any typed numbers.
    nums = list(dict.fromkeys(n.strip().upper() for n in re.split(r"[\s,;]+", sale_numbers or "") if n.strip()))
    ids = []
    for raw in (sale_ids or "").split(","):
        try:
            ids.append(_uuid.UUID(raw.strip()))
        except ValueError:
            continue
    ids = list(dict.fromkeys(ids))
    if not nums and not ids:
        return RedirectResponse(url="/sales?error=" + quote("Select sales in the table or enter Sale Numbers."), status_code=302)
    if len(nums) + len(ids) > 500:
        return RedirectResponse(url="/sales?error=" + quote("At most 500 sales per change."), status_code=302)
    conds = []
    if nums:
        conds.append(func.upper(Sale.sale_number).in_(nums))
    if ids:
        conds.append(Sale.id.in_(ids))
    sales = (await db.execute(select(Sale).where(or_(*conds)))).scalars().all()
    found = {s.sale_number.upper() for s in sales}
    missing = [n for n in nums if n not in found]
    changed = []
    for s in sales:
        if not s.sold_at or s.sold_at.date() == target:
            continue
        old_sold, old_exp = s.sold_at, s.warranty_expires_at
        new_sold = _dt.combine(target, old_sold.time())
        s.sold_at = new_sold
        if old_exp is not None:
            s.warranty_expires_at = old_exp + (new_sold - old_sold)
        await audit(db, user=current_user, action="SALE_DATE_CHANGED",
                    table_name="sales", record_id=str(s.id),
                    old_value={"sale_number": s.sale_number, "sold_at": old_sold,
                               "warranty_expires_at": old_exp},
                    new_value={"sale_number": s.sale_number, "sold_at": new_sold,
                               "warranty_expires_at": s.warranty_expires_at},
                    request=request)
        changed.append(s.sale_number)
    await db.commit()
    msg = f"{len(changed)} sale(s) moved to {target.strftime('%d-%m-%Y')}"
    if changed:
        msg += ": " + ", ".join(sorted(changed)[:20]) + ("…" if len(changed) > 20 else "")
    unchanged = len(sales) - len(changed)
    if unchanged:
        msg += f" — {unchanged} already on that date"
    if missing:
        msg += f" — not found: {', '.join(missing[:20])}"
    return RedirectResponse(url="/sales?success=" + quote(msg), status_code=302)


@router.post("/sales/bulk-delete")
async def bulk_delete_sales(
    request: Request,
    sale_ids: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Sales List's Delete Selected — PERMANENTLY removes the chosen sale records.

    Guard rails, because this is a hard delete of financial data:
      * admin only;
      * a sale that anything else references (credit-note Returns, customer
        receipts, care warranties/tickets/pairings — read live from the FK
        catalog) is SKIPPED and reported, never cascaded: deleting a sale must
        not silently take its credit notes or payment receipts with it;
      * each sale is audited (SALE_DELETED, with its old values) before removal;
      * a device left in "sold" with no sale behind it is moved back to the
        stage it was sold from, with a StageMovement, so inventory stays true.
    The uploaded invoice PDF, if any, is left on disk.
    """
    from sqlalchemy.exc import IntegrityError
    from utils.fk_purge import referenced_parent_ids

    if not _can_delete_sales(current_user):
        raise HTTPException(status_code=403, detail="Only an admin can permanently delete sales.")

    ids: list = []
    for raw in sale_ids.split(","):
        raw = raw.strip()
        if not raw:
            continue
        try:
            ids.append(_uuid.UUID(raw))
        except ValueError:
            continue
    ids = list(dict.fromkeys(ids))
    if not ids:
        return RedirectResponse(url="/sales?error=Select+at+least+one+sale", status_code=302)
    if len(ids) > MAX_SALES_DELETE:
        return RedirectResponse(
            url=f"/sales?error=Select+at+most+{MAX_SALES_DELETE}+sales+per+delete", status_code=302)

    sales = (await db.execute(select(Sale).where(Sale.id.in_(ids)))).scalars().all()
    blocked_ids = await referenced_parent_ids(db, "sales", [s.id for s in sales])
    deletable = [s for s in sales if s.id not in blocked_ids]
    blocked_n = len(sales) - len(deletable)

    deleted_n = reverted_n = 0
    if deletable:
        device_ids = {s.device_id for s in deletable}
        devices = {d.id: d for d in (await db.execute(
            select(Device).where(Device.id.in_(device_ids)))).scalars().all()}

        sale_nos_by_device: dict = {}
        for s in deletable:
            dev = devices.get(s.device_id)
            sale_nos_by_device.setdefault(s.device_id, []).append(s.sale_number)
            await audit(db, user=current_user, action="SALE_DELETED",
                        table_name="sales", record_id=str(s.id),
                        old_value={
                            "sale_number": s.sale_number,
                            "barcode": dev.barcode if dev else None,
                            "price": str(s.sale_price),
                            "customer": s.customer_name,
                            "invoice_no": s.invoice_no,
                            "sold_by": s.sold_by,
                            "sold_at": s.sold_at.isoformat() if s.sold_at else None,
                        },
                        request=request)
            await db.delete(s)
        await db.flush()
        deleted_n = len(deletable)

        # Move a device back out of "sold" when (a) no sale is left behind it,
        # or (b) one of the sales just deleted is the one that put it into
        # Sold — its latest move into Sold carries that sale's "Sold — SALE-x"
        # note (2026-10-19). (b) matters now that any stage can be sold: a
        # returned tag with an older sale, re-sold from Stock In by mistake,
        # used to stay stuck in Sold after that mistaken sale was deleted.
        # It goes back to the stage it was sold FROM; a tag that was already
        # Sold (a second sale) correctly stays Sold.
        still_sold_ids = set((await db.execute(
            select(Sale.device_id).where(Sale.device_id.in_(device_ids)).distinct()
        )).scalars().all())
        in_sold = [d for d in devices.values() if d.current_stage == DeviceStage.sold]
        latest_into_sold = {}
        if in_sold:
            latest_into_sold = {
                mv.device_id: mv for mv in (await db.execute(
                    select(StageMovement)
                    .where(StageMovement.device_id.in_([d.id for d in in_sold]),
                           StageMovement.to_stage == DeviceStage.sold)
                    .order_by(StageMovement.device_id, StageMovement.moved_at.desc())
                    .distinct(StageMovement.device_id)
                )).scalars().all()
            }
        for dev in in_sold:
            mv = latest_into_sold.get(dev.id)
            deleted_notes = {f"Sold — {n}" for n in sale_nos_by_device.get(dev.id, [])}
            caused_by_deleted = bool(mv and (mv.notes or "") in deleted_notes)
            if dev.id in still_sold_ids and not caused_by_deleted:
                continue  # an older sale still stands behind its Sold stage
            back_to = (mv.from_stage if mv and mv.from_stage else DeviceStage.ready_to_sale)
            if back_to == DeviceStage.sold:
                continue  # was already Sold before the deleted sale — stays Sold
            if mv and mv.exited_at is None:
                mv.exited_at = app_now()
            dev.current_stage = back_to
            dev.updated_at = app_now()
            db.add(StageMovement(
                device_id=dev.id, from_stage=DeviceStage.sold, to_stage=back_to,
                moved_by=current_user.username,
                notes=f"Sale deleted — {', '.join(sale_nos_by_device.get(dev.id, []))}"))
            reverted_n += 1

        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            return RedirectResponse(
                url="/sales?error=Could+not+delete+—+a+selected+sale+is+still+referenced+elsewhere",
                status_code=302)

    qs = []
    if deleted_n:
        msg = f"{deleted_n} sale(s) permanently deleted"
        if reverted_n:
            msg += f"; {reverted_n} tag(s) moved back out of Sold"
        qs.append("success=" + quote_plus(msg))
    skipped_msgs = []
    if blocked_n:
        skipped_msgs.append(f"{blocked_n} not deleted — linked to credit notes, receipts or warranty records")
    missing_n = len(ids) - len(sales)
    if missing_n:
        skipped_msgs.append(f"{missing_n} not found")
    if skipped_msgs:
        qs.append("error=" + quote_plus("; ".join(skipped_msgs)))
    return RedirectResponse(url="/sales" + ("?" + "&".join(qs) if qs else ""), status_code=302)


@router.post("/sales/qc-reports")
async def bulk_qc_reports(
    barcodes: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_module_perm("sales", "export")),
):
    """Bulk QC (2026-10-28): the ticked Ready for Sale tags' latest Stress / QC
    report PDFs in one zip (services/qc_reports.py)."""
    from services.qc_reports import MAX_TAGS, build_qc_zip, zip_response
    tags = [b for b in re.split(r"[,\s]+", barcodes or "") if b]
    if not tags:
        return JSONResponse({"ok": False, "error": "Select at least one tag."}, status_code=400)
    if len(tags) > MAX_TAGS:
        return JSONResponse({"ok": False, "error": f"Select at most {MAX_TAGS:,} tags per download."}, status_code=400)
    data, found, missing = await build_qc_zip(db, tags)
    if not found:
        return JSONResponse({"ok": False, "error": "None of the selected tags has a saved QC report."}, status_code=404)
    return zip_response(data, f"QC_Reports_{len(found)}_tags_{app_now():%d%m%Y_%H%M}.zip", len(found), len(missing))


@router.get("/sales/export-selected", response_class=HTMLResponse)
async def export_selected_get(request: Request, current_user: User = Depends(allowed)):
    """Redirect GET to sales list (form should POST)."""
    return RedirectResponse(url="/sales", status_code=302)


@router.post("/sales/export-selected")
async def export_selected_sales(
    sale_ids: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
):
    """Export selected sales rows as CSV. Receives comma-separated Sale UUIDs."""
    from routers.reports import _latest_transfer_type_by_device

    ids = [sid.strip() for sid in sale_ids.split(",") if sid.strip()]
    if not ids:
        return RedirectResponse(url="/sales", status_code=302)

    result = await db.execute(
        select(Sale, Device.id.label("device_id"), Device.barcode, Device.brand, Device.model,
               Device.grade, Device.sub_category, Lot.lot_number)
        .join(Device, Sale.device_id == Device.id)
        .join(Lot, Device.lot_id == Lot.id)
        .where(Sale.id.in_(ids))
        .order_by(Sale.sold_at.desc())
    )
    rows = result.all()
    stage_by_device = await _latest_transfer_type_by_device(db, [row.device_id for row in rows])
    from utils.sales_person import linked_name_map, sales_person_display as _sp_display
    _sp_names = await linked_name_map(db)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Sale#", "Invoice Number", "Date", "Barcode", "Brand", "Model", "Lot", "Grade",
                     "Price", "Customer", "Phone", "Payment", "Sold By", "Sales Person", "Category", "Stage", "Remarks"])
    for row in rows:
        s = row.Sale
        transfer_type = stage_by_device.get(row.device_id)
        writer.writerow([
            s.sale_number,
            s.invoice_no or "",
            s.sold_at.strftime("%Y-%m-%d"),
            row.barcode, row.brand, row.model, row.lot_number,
            row.grade.value if row.grade else "",
            float(s.sale_price or 0),
            s.customer_name or "", s.customer_phone or "",
            s.payment_mode or "", s.sold_by or "", _sp_display(s, _sp_names), row.sub_category or "",
            (transfer_type or "").replace("_", " ").title(), s.notes or "",
        ])
    output.seek(0)
    return await _strip_prices(Response(
        content=output.getvalue().encode(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=sales_selected.csv"},
    ), current_user, "sales_list", ["Price"])


@router.post("/sales/parse-invoice-pdf")
async def parse_invoice_pdf(
    pdf: UploadFile = File(...),
    current_user=Depends(allowed),
):
    """Accept a PDF upload, save it, and attempt best-effort field extraction."""
    upload_dir = Path("uploads/sale_invoices")
    upload_dir.mkdir(parents=True, exist_ok=True)
    safe_name = f"inv_{int(time.time())}_{pdf.filename}"
    dest = upload_dir / safe_name
    with open(dest, "wb") as f:
        shutil.copyfileobj(pdf.file, f)

    result: dict = {"file_path": str(dest).replace("\\", "/")}

    # Best-effort text extraction — works if pdfplumber is installed
    try:
        import pdfplumber
        with pdfplumber.open(dest) as doc:
            text_content = " ".join(p.extract_text() or "" for p in doc.pages)

        # Total / sale price
        m = re.search(r"(?i)total\s*[:\s]+(?:INR|Rs\.?|₹)?\s*([\d,]+\.?\d*)", text_content)
        if m:
            result["sale_price"] = m.group(1).replace(",", "")

        # Customer / bill-to name
        m = re.search(r"(?i)(?:customer|bill\s*to|sold\s*to)\s*[:\s]+([A-Z][^\n]{2,50})", text_content)
        if m:
            result["customer_name"] = m.group(1).strip()

        # Invoice / PO number
        m = re.search(r"(?i)(?:invoice\s*no|inv\.?\s*no|po\s*number)\s*[.:\s]+([A-Z0-9/_-]+)", text_content)
        if m:
            result["invoice_no"] = m.group(1).strip()
    except ImportError:
        pass  # pdfplumber not installed — file is saved, fields will be empty
    except Exception:
        pass  # extraction failed — still return file_path

    return JSONResponse(result)


# NOTE: /sales/data MUST stay above /sales/{sale_id}. FastAPI matches in
# registration order, so the parameterised route would otherwise capture
# "data" as a sale id and 404.
def _parse_simple_date(s: str):
    if not s:
        return None
    try:
        return datetime.strptime(s.strip(), "%Y-%m-%d")
    except ValueError:
        return None


def _sales_filters(q, sale_no, sold_by_filter, customer, grade, lot_id, date_from="", date_to="",
                   stock_type="", sale_type="", invoice="", all_records=False):
    """Filter clauses shared by the Sales list page, its data endpoint, and
    its CSV export, so none of the three can ever disagree about what the
    filters mean. ₹0 return records are left out (real_sale) unless
    all_records — for callers that only want the filters the user picked."""
    from sqlalchemy import or_ as _or, and_ as _and, not_ as _not
    import uuid as _uuid
    from utils.sales_person import back_for_repair_sale, real_sale, repaired_sale

    def _many(v):    # multi-select filters post "a,b,c" (2026-12-16)
        return [x.strip() for x in str(v or "").split(",") if x.strip()]
    w = [] if all_records else [real_sale()]
    if q:
        # One search box (2026-12-16, Pankaj): Tag Number, Brand, Model,
        # Customer, Invoice Number and Sale#.
        like = f"%{q.strip()}%"
        w.append(_or(Device.barcode.ilike(like), Device.brand.ilike(like),
                     Device.model.ilike(like), Sale.customer_name.ilike(like),
                     Sale.invoice_no.ilike(like), Sale.sale_number.ilike(like)))
    if sale_no:
        w.append(Sale.sale_number.ilike(f"%{sale_no}%"))
    sp = _many(sold_by_filter)
    if sp:
        # Linked Sales Persons (several may be ticked; picking a manager in the
        # tree ticks the people who report to them too).
        w.append(Sale.sales_person_username.in_(sp))
    if customer:
        w.append(Sale.customer_name.ilike(f"%{customer}%"))
    if invoice:
        # One invoice exactly (2026-11-12: links from the TeleSales Dashboard);
        # sales without an invoice number go by their Sale#.
        w.append(func.coalesce(func.nullif(func.trim(Sale.invoice_no), ""), Sale.sale_number) == invoice.strip())
    gr = _many(grade)
    if gr:
        w.append(Device.grade.in_(gr))
    lots = []
    for x in _many(lot_id):
        try:
            lots.append(_uuid.UUID(x))
        except ValueError:
            pass
    if lots:
        w.append(Device.lot_id.in_(lots))
    d_from = _parse_simple_date(date_from)
    if d_from:
        w.append(Sale.sold_at >= d_from)
    d_to = _parse_simple_date(date_to)
    if d_to:
        w.append(Sale.sold_at <= d_to.replace(hour=23, minute=59, second=59))
    # Stock Type / Sale Type (2026-10-22) — same rules as the table's Stock
    # Type and Invoice columns: As-Is = the tag has a Sub-Lot Number;
    # Replaced = a ₹0 sale on a tag marked "Replaced with …"; Credit Note =
    # Payment Mode "Credit Note"; Repaired (2026-12-31) = the same laptop given back
    # to its customer after repair; Back for Repair = the sold laptop is with us for
    # repair now; Normal = everything else (no badge).
    sub_lot = func.coalesce(func.trim(Device.sub_lot_number), "")
    st = set(_many(stock_type))
    if st and not st >= {"as_is", "finish_good"}:
        w.append(sub_lot != "" if "as_is" in st else sub_lot == "")
    is_replaced = _and(_not(repaired_sale()), func.coalesce(func.trim(Device.replaced), "").ilike("Replaced with %"),
                       func.coalesce(Sale.sale_price, 0) == 0)
    is_cn = func.coalesce(Sale.payment_mode, "") == "Credit Note"
    kinds = {"replaced": is_replaced, "credit_note": is_cn, "repaired": _and(repaired_sale(), _not(is_cn)),
             "back_repair": back_for_repair_sale(),
             "normal": _and(_not(is_replaced), _not(is_cn), _not(repaired_sale()),
                            _not(back_for_repair_sale()))}
    stp = [kinds[k] for k in _many(sale_type) if k in kinds]
    if stp and len(stp) < len(kinds):
        w.append(_or(*stp))
    return w


def _sales_tile_conds(q="", sale_no="", sold_by_filter="", customer="", grade="", lot_id="", date_from="",
                      date_to="", stock_type="", sale_type="", invoice=""):
    """(device conditions, by_sale) for the Sales page tiles (2026-12-22, Pankaj:
    the filter bar applies to the tiles too). Grade, Lot, Stock Type and the search
    box narrow the tags themselves. A filter about the sale (Sales Person, Sale
    Type, dates, invoice, customer) can only match a tag through its sale, so then
    by_sale is True and only tags with a matching sale are counted."""
    sale_only = _sales_filters("", sale_no, sold_by_filter, customer, "", "", date_from, date_to,
                               "", sale_type, invoice=invoice, all_records=True)
    if sale_only:
        ids = (select(Sale.device_id).select_from(Sale)
               .join(Device, Sale.device_id == Device.id).join(Lot, Device.lot_id == Lot.id)
               .where(*_sales_filters(q, sale_no, sold_by_filter, customer, grade, lot_id, date_from, date_to,
                                      stock_type, sale_type, invoice=invoice))
               .correlate(None))
        return [Device.id.in_(ids)], True
    w = _sales_filters("", "", "", "", grade, lot_id, "", "", stock_type, "", all_records=True)
    if q:
        like = f"%{q.strip()}%"
        w.append(or_(Device.barcode.ilike(like), Device.brand.ilike(like), Device.model.ilike(like),
                     Device.id.in_(select(Sale.device_id).where(or_(
                         Sale.customer_name.ilike(like), Sale.invoice_no.ilike(like),
                         Sale.sale_number.ilike(like))))))
    return w, False


def _sales_search_filter(search: str):
    """DataTables' own search-box clause, factored out of /sales/data so
    /sales/ids (Select All) can never disagree with it about what the live
    search box matches."""
    if not search:
        return []
    like = f"%{search}%"
    return [or_(
        Device.barcode.ilike(like), Device.brand.ilike(like),
        Device.model.ilike(like), Sale.sale_number.ilike(like),
        Sale.customer_name.ilike(like), Sale.sales_person.ilike(like),
        # a linked Sales Person matches on the user's full name / username too
        Sale.sales_person_username.in_(select(User.username).where(
            or_(User.full_name.ilike(like), User.username.ilike(like)))),
        Sale.sold_by.ilike(like), Lot.lot_number.ilike(like),
        Sale.invoice_no.ilike(like),
        # Block ID of a sale made from Block Tags "Sell".
        Sale.sale_number.in_(
            select(func.substr(BlockRecordItem.notes, len(SOLD_NOTE_PREFIX) + 1))
            .join(BlockRecord, BlockRecordItem.block_record_id == BlockRecord.id)
            .where(BlockRecord.block_id.ilike(like),
                   BlockRecordItem.notes.like(SOLD_NOTE_PREFIX + "%"))),
    )]


@router.get("/sales/data")
async def sales_list_data(
    request: Request,
    draw: int = Query(default=1),
    start: int = Query(default=0),
    length: int = Query(default=25),
    q: str = Query(default=""),
    sale_no: str = Query(default=""),
    sold_by_filter: str = Query(default=""),
    invoice: str = Query(default=""),
    customer: str = Query(default=""),
    grade: str = Query(default=""),
    lot_id: str = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    stock_type: str = Query(default=""),
    sale_type: str = Query(default=""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
):
    """DataTables server-side feed for the Sales list.

    The page used to render every sale into the HTML. At ~1,000 sales that was
    fine; after the July backfill took it to ~9,900 the response reached 17 MB
    and would hang a browser tab. Paging over the wire instead keeps the
    response a few tens of KB.

    This deliberately does NOT reintroduce the problem fixed on 2026-07-07,
    where server-side paging hid records behind a page cap: DataTables' own
    search and paging drive this endpoint, so every record is still reachable
    from the table — the difference is only how much travels per request.
    """
    from sqlalchemy import desc as _desc, asc as _asc
    from models.role_permissions import has_perm as _hp

    role = getattr(current_user.role, "value", current_user.role)
    show_pricing = _hp(role, "sales_list", "pricing")   # Permission Matrix -> Sales List -> Pricing
    # Edit pencil (2026-12-15): Sales List Edit + Pricing Add, same as the routes.
    from utils.price_export import price_add_block as _pab
    _can_edit_sale = _hp(role, "sales_list", "edit") and _pab(current_user, "sales", "/sales") is None

    base_join = (
        select(Sale, Device.barcode, Device.brand, Device.model, Device.grade,
               Lot.lot_number, Lot.buying_price, Lot.qty, Device.sub_lot_number,
               Device.device_price, Device.id.label("device_id"), Device.replaced,
               Device.entity)
        .join(Device, Sale.device_id == Device.id)
        .join(Lot, Device.lot_id == Lot.id)
    )
    count_join = (
        select(func.count())
        .select_from(Sale)
        .join(Device, Sale.device_id == Device.id)
        .join(Lot, Device.lot_id == Lot.id)
    )
    revenue_join = (
        select(func.coalesce(func.sum(Sale.sale_price), 0))
        .select_from(Sale)
        .join(Device, Sale.device_id == Device.id)
        .join(Lot, Device.lot_id == Lot.id)
    )

    page_filters = _sales_filters(q, sale_no, sold_by_filter, customer, grade, lot_id, date_from, date_to,
                   stock_type, sale_type, invoice=invoice)

    # DataTables' own search box, on top of the page's filter bar.
    search = (request.query_params.get("search[value]") or "").strip()
    search_filters = _sales_search_filter(search)

    total = (await db.execute(count_join.where(*page_filters))).scalar() or 0
    filtered = (await db.execute(
        count_join.where(*page_filters, *search_filters))).scalar() or 0
    revenue = float((await db.execute(
        revenue_join.where(*page_filters, *search_filters))).scalar() or 0)

    # Sorting. Only columns with a real SQL expression are sortable; anything
    # else falls back to sale date so an unmapped index cannot 500 the table.
    # Order (2026-12-23): 0 tick, 1 Sale#, 2 Invoice, 3 Date, 4 Sales Person,
    # 5 Customer, 6 Tag, 7 Brand/Model, 8 Lot, 9 Grade, 10 Stock Type, then with
    # pricing 11 Cost, 12 Price, 13 Margin, 14 Payment, 15 By; without pricing
    # 11 Payment, 12 By. Then Download and Action. Must match templates/sales/list.html.
    stock_type_expr = case((func.coalesce(Device.sub_lot_number, "") != "", 1), else_=0)
    col_map = {1: Sale.sale_number, 2: Sale.invoice_no, 3: Sale.sold_at, 4: Sale.sales_person,
               5: Sale.customer_name, 6: Device.barcode, 9: Device.grade, 10: stock_type_expr}
    if show_pricing:
        col_map.update({12: Sale.sale_price, 14: Sale.payment_mode, 15: Sale.sold_by})
    else:
        col_map.update({11: Sale.payment_mode, 12: Sale.sold_by})
    try:
        order_col = int(request.query_params.get("order[0][column]", 3))
    except ValueError:
        order_col = 3
    order_dir = request.query_params.get("order[0][dir]", "desc")
    sort_expr = col_map.get(order_col, Sale.sold_at)
    order_by = _asc(sort_expr) if order_dir == "asc" else _desc(sort_expr)

    rows = (await db.execute(
        base_join.where(*page_filters, *search_filters)
        .order_by(order_by, Sale.sale_number)   # tie-break, so paging is stable
        .offset(max(0, start)).limit(min(max(1, length), 500))
    )).all()

    parts_badges = await parts_badge_map(db, [r.device_id for r in rows])
    block_by_sale = await block_id_by_sale_number(db, [r.Sale.sale_number for r in rows])
    from utils.sales_person import is_repaired_sale, linked_name_map, sales_person_display as _sp_display
    _sp_names = await linked_name_map(db)

    def esc(v):
        from html import escape
        return escape(str(v)) if v is not None else ""

    # Replacement sales (2026-10-21): the Invoice column shows the invoice the
    # customer's ORIGINAL tag (the one in "Replaced with <tag>") was sold on —
    # its latest sale that has an invoice number. One query per page.
    _orig_tags = {}
    for r in rows:
        _rt = (r.replaced or "").strip()
        if _rt.startswith("Replaced with ") and not float(r.Sale.sale_price or 0) and not is_repaired_sale(r.Sale):
            _orig_tags[r.Sale.id] = _rt[len("Replaced with "):].strip().upper()
    orig_invoice = {}
    if _orig_tags:
        for _bc, _inv in (await db.execute(
            select(func.upper(Device.barcode), Sale.invoice_no)
            .join(Device, Device.id == Sale.device_id)
            .where(func.upper(Device.barcode).in_(set(_orig_tags.values())),
                   func.coalesce(func.trim(Sale.invoice_no), "") != "")
            .order_by(Sale.sold_at.desc())
        )).all():
            orig_invoice.setdefault(_bc, _inv)

    from utils.sales_person import back_for_repair_sale
    back_for_repair = set((await db.execute(select(Sale.id).where(
        Sale.id.in_([r.Sale.id for r in rows]), back_for_repair_sale()))).scalars().all()) if rows else set()

    data = []
    for r in rows:
        s = r.Sale
        gv = getattr(r.grade, "value", r.grade) or "—"
        # Replace Now (Product Return) replacement sale: same test the Returns
        # page uses — Device.replaced "Replaced with <tag>" and a ₹0 sale.
        repl_text = (r.replaced or "").strip()
        is_replacement = (repl_text.startswith("Replaced with ") and not float(s.sale_price or 0)
                          and not is_repaired_sale(s))
        invoice_cell = (f'<span class="font-monospace">{esc(s.invoice_no)}</span>' if s.invoice_no
                        else '<span class="text-muted">—</span>')
        if is_replacement:
            repl_badge = f'<span class="badge bg-info text-dark">{esc(repl_text)}</span>'
            # Invoice of the original (replaced) tag's sale above the badge;
            # this ₹0 sale's own invoice only if the original has none.
            _inv = orig_invoice.get(_orig_tags.get(s.id, "")) or s.invoice_no
            # No "—" above the badge when there is no invoice number.
            invoice_cell = (f'<span class="font-monospace">{esc(_inv)}</span><br>{repl_badge}'
                            if _inv else repl_badge)
        elif s.payment_mode == "Credit Note":
            # Credit Note ₹0 sale (Payment Invoice Done): badge under the
            # Payment Invoice number, same layout as the Replaced badge.
            cn_badge = '<span class="badge bg-warning text-dark">Credit Note</span>'
            invoice_cell = (f'<span class="font-monospace">{esc(s.invoice_no)}</span><br>{cn_badge}'
                            if s.invoice_no else cn_badge)
        elif is_repaired_sale(s):
            rp_badge = ('<span class="badge bg-success-subtle text-success-emphasis" '
                        'title="Same laptop handed back to the customer after repair">Repaired</span>')
            invoice_cell = (f'<span class="font-monospace">{esc(s.invoice_no)}</span><br>{rp_badge}'
                            if s.invoice_no else rp_badge)
        if s.id in back_for_repair:      # beside a Replaced / Repaired badge when the sale has one
            bk_badge = ('<span class="badge bg-warning-subtle text-warning-emphasis" '
                        'title="The customer sent this laptop back; it is with us for repair">Back for Repair</span>')
            invoice_cell = (invoice_cell + "<br>" + bk_badge
                            if s.invoice_no or 'class="badge' in invoice_cell else bk_badge)
        cells = [
            f'<input type="checkbox" class="row-check" value="{s.id}">',
            (f'<a href="/sales/{s.id}" class="text-decoration-none fw-semibold text-nowrap">{esc(s.sale_number)}</a>'
             + (f'<div class="small text-muted text-nowrap" title="Sold from Block Tags">'
                f'(Box - {esc(block_by_sale[s.sale_number])})</div>'
                if s.sale_number in block_by_sale else '')),
            invoice_cell,
            s.sold_at.strftime("%d-%m-%Y") if s.sold_at else "—",
            # Linked → the user's full name only (username on hover); typed
            # text only for sales not linked yet (2026-11-12, Pankaj).
            (f'<span title="@{esc(s.sales_person_username)}">{esc(_sp_display(s, _sp_names))}</span>' if s.sales_person_username
             else (esc(s.sales_person.strip()) + ('<div><span class="badge bg-info-subtle text-info-emphasis" style="font-size:.62rem" '
                                                       'title="Inter-company sale — the tag was not marked Sold">inter-company</span></div>'
                                                       if s.sales_person.strip() == "Internal Only" else  # Internal Only: no user by design (2026-11-18)
                   '<div><span class="badge bg-warning-subtle text-warning-emphasis" style="font-size:.62rem">not linked</span></div>')
                   if (s.sales_person or "").strip() else '—')),
            esc(s.customer_name or "—"),
            (f'<span class="text-nowrap"><a href="/devices/{esc(r.barcode)}" class="text-decoration-none"><code>{esc(r.barcode)}</code></a>'
             + parts_badges.get(str(r.device_id), '') + '</span>'
             + (f'<div class="small text-muted">{esc(r.entity)}</div>' if r.entity else '')),
            esc(f"{r.brand or ''} {r.model or ''}".strip()),
            f'<a href="/devices?lot={esc(r.lot_number)}" class="text-decoration-none">'
            f'<span class="badge bg-info text-dark">{esc(r.lot_number)}</span></a>',
            esc(gv),
            # Stock Type: "As-Is Lot" when the tag has a sub-lot, else "Finish Good"
            ('<span class="badge bg-warning text-dark">As-Is Lot</span>' if (r.sub_lot_number or "").strip()
             else '<span class="badge bg-success">Finish Good</span>'),
        ]
        if show_pricing:
            # Same rule as Ready for Sale's Unit Cost (services/ready_pricing.
            # unit_price): the tag's own Device Price when set, otherwise the
            # lot average (buying price / qty), marked "avg".
            if r.device_price:
                cost_unit, cost_is_avg = float(r.device_price), False
            elif r.qty and r.qty > 0 and r.buying_price:
                cost_unit, cost_is_avg = float(r.buying_price) / r.qty, True
            else:
                cost_unit, cost_is_avg = 0.0, False
            price = float(s.sale_price or 0)
            margin = price - cost_unit
            mcls = "text-success" if margin > 0 else ("text-danger" if margin < 0 else "text-muted")
            avg_tag = (' <span class="text-muted ms-1" style="font-size:.7rem">avg</span>'
                       if cost_is_avg else '')
            cells += [
                (f'<span class="text-nowrap fw-semibold">₹{cost_unit:,.0f}{avg_tag}</span>'
                 if cost_unit else '<span class="text-muted">—</span>'),
                f'<span class="fw-semibold text-success">₹{price:,.0f}</span>',
                (f'<span class="fw-semibold {mcls}">{"+" if margin >= 0 else ""}₹{margin:,.0f}</span>'
                 if cost_unit else '<span class="text-muted">—</span>'),
            ]
        cells += [
            ('<span class="badge bg-info text-dark">Replaced</span>' if is_replacement
             else '<span class="badge bg-warning text-dark">Credit Note</span>' if s.payment_mode == "Credit Note"
             else f'<span class="badge bg-secondary">{esc(s.payment_mode or "—")}</span>'),
            f'<span class="text-muted">{esc(s.sold_by or "—")}</span>',
            (f'<a href="/sales/{s.id}/download-invoice" class="btn btn-outline-secondary btn-sm py-0 px-1" '
             f'title="Download Invoice"><i class="bi bi-download"></i></a>'
             if s.invoice_file_path else '<span class="text-muted small">—</span>'),
            (f'<div class="d-flex gap-1">'
             f'<a href="/sales/{s.id}" class="btn btn-outline-info btn-sm py-0 px-1" title="View Detail"><i class="bi bi-eye"></i></a>'
             f'<a href="/invoices/print/{s.id}" target="_blank" class="btn btn-outline-secondary btn-sm py-0 px-1" title="Invoice"><i class="bi bi-receipt"></i></a>'
             f'<a href="/invoices/waybill/{s.id}" target="_blank" class="btn btn-outline-primary btn-sm py-0 px-1" title="Waybill"><i class="bi bi-truck"></i></a>'
             + (f'<a href="/sales/{s.id}/edit-invoice" class="btn btn-outline-warning btn-sm py-0 px-1" title="Edit sale (all tags on this invoice)"><i class="bi bi-pencil"></i></a>'
                if _can_edit_sale else '') +
             f'</div>'),
        ]
        data.append(cells)

    return JSONResponse({
        "draw": draw,
        "recordsTotal": total,
        "recordsFiltered": filtered,
        "data": data,
        # Revenue for everything the filters match, not just this page — the
        # footer total would otherwise only add up the 25 rows on screen.
        "revenueFiltered": revenue if show_pricing else None,   # Pricing View (2026-11-03)
        "showPricing": show_pricing,
    })


# NOTE: /sales/export MUST also stay above /sales/{sale_id} for the same
# reason /sales/data does — FastAPI would otherwise match "export" as a
# sale id and 404.
@router.get("/sales/export")
async def export_sales_filtered(
    q: str = Query(default=""),
    sale_no: str = Query(default=""),
    sold_by_filter: str = Query(default=""),
    invoice: str = Query(default=""),
    customer: str = Query(default=""),
    grade: str = Query(default=""),
    lot_id: str = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    stock_type: str = Query(default=""),
    sale_type: str = Query(default=""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
):
    """CSV export of exactly what the /sales table is currently showing —
    same _sales_filters() the page and /sales/data use, so this can never
    drift from the filtered view. Distinct from /reports/export/sales
    ("Export All CSV", always unfiltered) and POST /sales/export-selected
    (only the checked rows)."""
    from routers.reports import _latest_transfer_type_by_device

    rows = (await db.execute(   # no row cap (2026-12-01)
        select(Sale, Device.id.label("device_id"), Device.barcode, Device.brand, Device.model,
               Device.grade, Device.sub_category, Lot.lot_number)
        .join(Device, Sale.device_id == Device.id)
        .join(Lot, Device.lot_id == Lot.id)
        .where(*_sales_filters(q, sale_no, sold_by_filter, customer, grade, lot_id, date_from, date_to,
                   stock_type, sale_type, invoice=invoice))
        .order_by(Sale.sold_at.desc())
    )).all()
    stage_by_device = await _latest_transfer_type_by_device(db, [row.device_id for row in rows])
    from utils.sales_person import linked_name_map, sales_person_display as _sp_display
    _sp_names = await linked_name_map(db)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Sale#", "Invoice Number", "Date", "Barcode", "Brand", "Model", "Lot", "Grade",
                     "Price", "Customer", "Phone", "Payment", "Sold By", "Sales Person", "Category", "Stage", "Remarks"])
    for row in rows:
        s = row.Sale
        transfer_type = stage_by_device.get(row.device_id)
        writer.writerow([
            s.sale_number, s.invoice_no or "", s.sold_at.strftime("%Y-%m-%d") if s.sold_at else "",
            row.barcode, row.brand, row.model, row.lot_number,
            row.grade.value if row.grade else "",
            float(s.sale_price or 0),
            s.customer_name or "", s.customer_phone or "",
            s.payment_mode or "", s.sold_by or "", _sp_display(s, _sp_names), row.sub_category or "",
            (transfer_type or "").replace("_", " ").title(), s.notes or "",
        ])
    output.seek(0)
    return await _strip_prices(Response(
        content=output.getvalue().encode(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=sales_filtered.csv"},
    ), current_user, "sales_list", ["Price"])


# NOTE: /sales/ids MUST also stay above /sales/{sale_id}, same reason as
# /sales/data and /sales/export above.
@router.get("/sales/ids")
async def sales_list_ids(
    search: str = Query(default=""),
    q: str = Query(default=""),
    sale_no: str = Query(default=""),
    sold_by_filter: str = Query(default=""),
    invoice: str = Query(default=""),
    customer: str = Query(default=""),
    grade: str = Query(default=""),
    lot_id: str = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    stock_type: str = Query(default=""),
    sale_type: str = Query(default=""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
):
    """Every Sale id matching the filter bar + DataTables search box, for
    "Select All" on the Sales list. Mirrors the fix already in place for the
    Ready to Sale table (/sales/ready/barcodes): with server-side paging only
    the current page's checkboxes exist in the DOM, so a plain
    querySelectorAll-based Select All only ever reached the page in view.
    Capped the same as the filtered CSV export so an unfiltered Select All on
    a huge table can't pull in an unbounded result set."""
    ids = (await db.execute(   # no cap (2026-12-16, Pankaj): Select All takes every match
        select(Sale.id)
        .join(Device, Sale.device_id == Device.id)
        .join(Lot, Device.lot_id == Lot.id)
        .where(
            *_sales_filters(q, sale_no, sold_by_filter, customer, grade, lot_id, date_from, date_to,
                   stock_type, sale_type, invoice=invoice),
            *_sales_search_filter(search.strip()),
        )
        .order_by(Sale.sold_at.desc())
    )).scalars().all()
    return JSONResponse({"ids": [str(i) for i in ids], "truncated": False})


@router.get("/sales/{sale_id}", response_class=HTMLResponse)
async def sale_detail(
    sale_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
):
    # UUID columns require proper UUID type — bare string comparison fails with asyncpg
    try:
        sale_uuid = _uuid.UUID(sale_id)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=404, detail="Sale not found")

    result = await db.execute(
        select(Sale, Device, Lot)
        .join(Device, Sale.device_id == Device.id)
        .join(Lot, Device.lot_id == Lot.id)
        .where(Sale.id == sale_uuid)
    )
    row = result.first()
    if not row:
        raise HTTPException(status_code=404, detail="Sale not found")
    sale, device, lot = row.Sale, row.Device, row.Lot
    block_id = (await block_id_by_sale_number(db, [sale.sale_number])).get(sale.sale_number)
    return templates.TemplateResponse("sales/detail.html", {
        "request": request,
        "current_user": current_user,
        "sale": sale,
        "device": device,
        "lot": lot,
        "block_id": block_id,
    })


DELIVERY_STATUSES = ("pending", "dispatched", "delivered")


@router.post("/sales/{sale_id}/transport")
async def sale_update_transport(
    sale_id: str,
    request: Request,
    transport_mode: str = Form(""),
    transport_via: str = Form(""),
    tracking_number: str = Form(""),
    dispatch_date: str = Form(""),
    delivery_status: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
):
    """Sale Detail -> Update Transport. Transport Mode and Delivery Courier
    come from Master Data (transport_mode / delivery_courier); Tracking Number
    is free text. Blank fields clear the stored value."""
    try:
        sale_uuid = _uuid.UUID(sale_id)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=404, detail="Sale not found")
    sale = (await db.execute(select(Sale).where(Sale.id == sale_uuid))).scalar_one_or_none()
    if not sale:
        raise HTTPException(status_code=404, detail="Sale not found")
    back = f"/sales/{sale_id}"
    status = (delivery_status or "").strip().lower()
    if status and status not in DELIVERY_STATUSES:
        return RedirectResponse(url=f"{back}?error=Invalid+delivery+status", status_code=302)
    when = None
    if dispatch_date.strip():
        try:
            when = datetime.strptime(dispatch_date.strip(), "%Y-%m-%d")
        except ValueError:
            return RedirectResponse(url=f"{back}?error=Invalid+dispatch+date", status_code=302)
    old = {"transport_mode": sale.transport_mode, "transport_via": sale.transport_via,
           "tracking_number": sale.tracking_number, "delivery_status": sale.delivery_status,
           "dispatch_date": sale.dispatch_date.isoformat() if sale.dispatch_date else None}
    sale.transport_mode = transport_mode.strip()[:30] or None
    sale.transport_via = transport_via.strip()[:100] or None
    sale.tracking_number = tracking_number.strip()[:100] or None
    sale.delivery_status = status or None
    sale.dispatch_date = when
    await audit(db, user=current_user, action="SALE_TRANSPORT_UPDATED", table_name="sales",
                record_id=str(sale.id), old_value=old,
                new_value={"transport_mode": sale.transport_mode, "transport_via": sale.transport_via,
                           "tracking_number": sale.tracking_number, "delivery_status": sale.delivery_status,
                           "dispatch_date": dispatch_date.strip() or None},
                request=request)
    await db.commit()
    return RedirectResponse(url=f"{back}?success=Transport+details+updated", status_code=302)


@router.get("/sales", response_class=HTMLResponse)
async def sales_list(
    request: Request,
    q: str = Query(default=""),
    sale_no: str = Query(default=""),
    sold_by_filter: str = Query(default=""),
    invoice: str = Query(default=""),
    customer: str = Query(default=""),
    grade: str = Query(default=""),
    lot_id: str = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    stock_type: str = Query(default=""),
    sale_type: str = Query(default=""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
):
    from sqlalchemy import case as sa_case

    # Rows are fetched by /sales/data (DataTables server-side), not here. This
    # page previously rendered all ~9,900 sales inline, producing a 17 MB
    # response that hung the browser. Only the count is needed now, for the
    # header stat.
    total = (await db.execute(
        select(func.count())
        .select_from(Sale)
        .join(Device, Sale.device_id == Device.id)
        .join(Lot, Device.lot_id == Lot.id)
        .where(*_sales_filters(q, sale_no, sold_by_filter, customer, grade, lot_id, date_from, date_to,
                   stock_type, sale_type, invoice=invoice))
    )).scalar() or 0
    sales = []

    # ── Registered device stats (single query) ───────────────────────────────
    tile_conds, tiles_by_sale = _sales_tile_conds(
        q, sale_no, sold_by_filter, customer, grade, lot_id, date_from, date_to, stock_type, sale_type, invoice)
    dev_stats = (await db.execute(
        select(
            func.count(Device.id).label("total"),
            func.count(sa_case((Device.current_stage == DeviceStage.sold, 1))).label("sold"),
        ).where(Device.is_active == True, Device.is_trashed == False, *tile_conds)
    )).one()
    total_registered = dev_stats.total
    total_devices_sold = dev_stats.sold
    total_available = total_registered - total_devices_sold
    from services import dash_widgets as _dw
    data_tiles = [
        _dw.kpi("Total Registered", _dw.num(total_registered),
                "tags in these sales" if tiles_by_sale else "", color="blue", icon="bi-upc-scan"),
        _dw.kpi("Sold", _dw.num(total_devices_sold), "", color="green", icon="bi-bag-check"),
        _dw.kpi("Available", _dw.num(total_available),
                "sold earlier, now back in stock" if tiles_by_sale else "", color="amber", icon="bi-box-seam"),
        _dw.kpi("Filtered Sales", _dw.num(total), "", color="cyan", icon="bi-receipt"),
    ]

    # ── Sales-user dropdown ──────────────────────────────────────────────────
    # Linked Sales Persons only (2026-11-12, Pankaj): [(username, full name)].
    from utils.sales_person import linked_name_map
    _names = await linked_name_map(db)
    sellers = sorted(((u, _names.get(u, u)) for u in (await db.execute(
        select(Sale.sales_person_username).distinct().where(Sale.sales_person_username.isnot(None))
    )).scalars().all()), key=lambda x: x[1].lower())
    # Report-To tree (2026-12-16, Pankaj): managers with their team under them,
    # like the India Zone dropdown on Dealer Management.
    from services.sales_person_tree import seller_tree
    seller_rows = await seller_tree(db, sellers)

    # ── Lot dropdown ─────────────────────────────────────────────────────────
    lots_result = await db.execute(select(Lot).order_by(Lot.lot_number))
    lots = lots_result.scalars().all()

    # Option C dashboard (2026-11-14, Pankaj) — services/sales_dash.py: the
    # page's filters apply; the date range sets the KPI period.
    dash_kpis, dash_widgets = [], []
    try:
        from services.sales_dash import build as _sales_dash
        from templates_config import _can
        dash_kpis, dash_widgets = await _sales_dash(
            db, _sales_filters(q, sale_no, sold_by_filter, customer, grade, lot_id, "", "", stock_type, sale_type, invoice=invoice),
            _parse_simple_date(date_from), _parse_simple_date(date_to), _can(current_user, "sales_list", "pricing"))
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Sales dashboard failed")
        from utils.db_safe import rollback_keep_user
        await rollback_keep_user(db, current_user)
    return templates.TemplateResponse("sales/list.html", {
        "request": request, "dash_kpis": dash_kpis, "dash_widgets": dash_widgets,
        "sales": sales,
        "lots": lots,
        "sellers": sellers, "seller_rows": seller_rows,
        "selected_lot": lot_id,
        "current_user": current_user,
        "total": total,
        "can_delete_sales": _can_delete_sales(current_user),
        # Filters
        "q": q,
        "sale_no": sale_no, "stock_type": stock_type, "sale_type": sale_type,
        "sold_by_filter": sold_by_filter,
        "customer": customer, "invoice": invoice,
        "grade": grade,
        "date_from": date_from,
        "date_to": date_to,
        "data_tiles": data_tiles,
    })


def _returns_filters(entity="", device_type="", brand="", return_type="", date_from="", date_to=""):
    """Product Return page filters (2026-12-02, Pankaj): Entities, Device Types,
    Makes (multi-select, comma-separated), Return Type, Return Date From / To.
    Returns (return_conds, device_conds, values) — return_conds for queries on
    Return joined to Device, device_conds for Device-only queries."""
    from datetime import datetime as _dt, timedelta as _td
    def _many(v):
        return [x.strip() for x in (v or "").split(",") if x.strip()]
    def _day(v):
        try:
            return _dt.strptime((v or "").strip(), "%Y-%m-%d")
        except ValueError:
            return None
    dev = []
    if _many(entity):
        dev.append(Device.entity.in_(_many(entity)))
    if _many(device_type):
        dev.append(Device.device_type.in_(_many(device_type)))
    if _many(brand):
        dev.append(func.lower(Device.brand).in_([b.lower() for b in _many(brand)]))
    ret = list(dev)
    if return_type in ("customer", "dealer"):
        ret.append(func.coalesce(Return.return_type, "customer") == return_type)
    d_from, d_to = _day(date_from), _day(date_to)
    if d_from:
        ret.append(Return.return_date >= d_from)
    if d_to:
        ret.append(Return.return_date < d_to + _td(days=1))
    values = {"f_entity": entity, "f_device_type": device_type, "f_brand": brand,
              "f_return_type": return_type, "f_from": date_from, "f_to": date_to}
    return ret, dev, (d_from, d_to), values


@router.get("/returns", response_class=HTMLResponse)
async def returns_list(request: Request, db: AsyncSession = Depends(get_db),
                       current_user: User = Depends(allowed),
                       entity: str = "", device_type: str = "", brand: str = "",
                       return_type: str = "", date_from: str = "", date_to: str = ""):
    # Device.entity + the Sale customer fields are pulled in here (not just
    # barcode/brand/model/sale_price/sale_number as before) so the Receipt
    # modal can render entirely from this one row — no per-receipt query.
    # Table (2026-11-27, Pankaj): Return Date, Tag No, Serial No, Make, Model,
    # CPU, Gen, RAM, Storage, Sale Date, Sale No, Sales Person, Return By, Paid
    # Repair, Reason, Condition, Receipt — whole Device / Sale rows so every
    # column (and the Receipt modal) renders from this one query.
    from utils.sales_person import linked_name_map, sales_person_display
    ret_conds, dev_conds, (d_from, d_to), f_values = _returns_filters(
        entity, device_type, brand, return_type, date_from, date_to)
    returns = (await db.execute(
        select(Return, Device, Sale)
        .join(Device, Return.device_id == Device.id)
        .join(Sale, Return.sale_id == Sale.id, isouter=True)   # Credit Note: no sale before Payment Invoice Done
        .where(*ret_conds)
        .order_by(Return.return_date.desc())
    )).all()

    # Replace Now (Product Return) replacement rows — these tags were never
    # "returned" (no Return record exists for them), they were sold at ₹0 as
    # a replacement for a returned tag. Device.replaced, prefixed "Replaced
    # with " by process_return above, flags them; merged into the same
    # table — DataTables re-sorts both blocks together by Return Date on init.
    from datetime import timedelta as _td
    rep_conds = list(dev_conds)
    if d_from:
        rep_conds.append(Sale.sold_at >= d_from)
    if d_to:
        rep_conds.append(Sale.sold_at < d_to + _td(days=1))
    replacements = (await db.execute(
        select(Device, Sale)
        .join(Sale, Sale.device_id == Device.id)
        .where(Device.replaced.like('Replaced with %'), Sale.sale_price == 0, *rep_conds)
        .order_by(Sale.sold_at.desc())
    )).all() if return_type in ("", "customer") else []
    _names = await linked_name_map(db)
    sales_person = {str(s.id): sales_person_display(s, _names)
                    for s in [r[2] for r in returns if r[2]] + [r[1] for r in replacements]}

    # Option C dashboard (2026-11-14, Pankaj) — services/returns_dash.py.
    dash_kpis, dash_widgets = [], []
    try:
        from services.returns_dash import build as _ret_dash
        from templates_config import _can
        dash_kpis, dash_widgets = await _ret_dash(db, _can(current_user, "sales_list", "pricing"),
                                                  ret_conds=ret_conds, dev_conds=dev_conds)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Returns dashboard failed")
        from utils.db_safe import rollback_keep_user
        await rollback_keep_user(db, current_user)
    from utils.master_data import entity_values
    from utils.device_types import DEVICE_TYPES_12
    brand_opts = sorted({(b or "").strip() for (b,) in (await db.execute(
        select(Device.brand).join(Return, Return.device_id == Device.id).distinct())).all() if (b or "").strip()},
        key=str.lower)
    return templates.TemplateResponse("sales/returns_list.html", {
        "request": request, "returns": returns, "replacements": replacements,
        "sales_person": sales_person,
        "current_user": current_user, "dash_kpis": dash_kpis, "dash_widgets": dash_widgets,
        "entity_opts": await entity_values(db), "type_opts": DEVICE_TYPES_12, "brand_opts": brand_opts,
        **f_values,
    })


@router.get("/returns/{return_id}/receipt", response_class=HTMLResponse)
async def return_receipt(return_id: str, request: Request, db: AsyncSession = Depends(get_db),
                         current_user: User = Depends(allowed)):
    """Standalone printable receipt — the Product Return list's Receipt
    button opens this in a new tab; a browser's own Print -> Save as PDF is
    the "downloadable copy". Quantity is always 1 (a Return is one device);
    Serial Number reuses Return.serial_captured (already existed, previously
    only ever populated with the barcode for Internal returns)."""
    try:
        rid = _uuid.UUID(return_id)
    except ValueError:
        raise HTTPException(404, "Return not found")
    row = (await db.execute(
        select(Return, Device.barcode, Device.brand, Device.model, Device.entity,
               Sale.customer_name, Sale.customer_phone, Sale.customer_address)
        .join(Device, Return.device_id == Device.id)
        .join(Sale, Return.sale_id == Sale.id, isouter=True)
        .where(Return.id == rid)
    )).first()
    if not row:
        raise HTTPException(404, "Return not found")
    ret, barcode, brand, model, entity, cust_name, cust_phone, cust_address = row
    return templates.TemplateResponse("sales/return_receipt.html", {
        "request": request, "current_user": current_user, "ret": ret,
        "barcode": barcode, "brand": brand, "model": model, "entity": entity,
        "customer_name": cust_name, "customer_phone": cust_phone, "customer_address": cust_address,
    })


async def _return_received_by_options(db: AsyncSession) -> list:
    """Active users' display names, for the Return New page's "Return
    Received By" dropdown (all three tabs)."""
    names = (await db.execute(
        select(User.full_name).where(User.status == True).order_by(User.full_name)
    )).scalars().all()
    return [n.strip() for n in names if n and n.strip()]


async def _return_form_response(db: AsyncSession, ctx: dict):
    """Render the Return New page, always with the Return Received By options,
    including when a submit is rejected and the form is shown again."""
    ctx.setdefault("return_received_by_options", await _return_received_by_options(db))
    return templates.TemplateResponse("sales/return_form.html", ctx)


def _current_received_by(user) -> str:
    """Return Received By (2026-10-29): always the signed-in user's display
    name — the field is shown disabled on every Return New tab."""
    return ((getattr(user, "full_name", "") or "").strip() or getattr(user, "username", "") or "").strip()


async def _valid_received_by(db: AsyncSession, value: str) -> str:
    """The submitted Return Received By name if it is an active user's display
    name (matched case-insensitively, returned in its stored spelling), else ""."""
    v = (value or "").strip().lower()
    if not v:
        return ""
    for n in await _return_received_by_options(db):
        if n.lower() == v:
            return n
    return ""


@router.get("/returns/new", response_class=HTMLResponse)
async def return_form(request: Request, db: AsyncSession = Depends(get_db),
                      current_user: User = Depends(allowed)):
    from models.cost_config import CostConfig
    row = (await db.execute(
        select(CostConfig).where(CostConfig.key == "default_paid_repair")
    )).scalar_one_or_none()
    default_paid_repair = float(row.value) if row else 1500.0
    return await _return_form_response(db, {
        "request": request, "current_user": current_user, "sale": None,
        "error": request.query_params.get("error"),
        "success": request.query_params.get("success"),
        "default_paid_repair": default_paid_repair,
        "active_tab": request.query_params.get("active_tab", "internal"),
    })


CHARGE_DECISIONS = ("payment_due", "waive_off")


def _charge_fields(amount, decision, waiver_reason) -> dict:
    """Paid Repair charge / waiver (2026-10-29) — same choice as Rental
    Return: with a charge (> 0) the processor picks Payment Due or Waive Off
    (optional reason); no charge -> no decision."""
    if not amount or Decimal(amount) <= 0:
        return {"charge_decision": None, "waiver_reason": None}
    d = decision if decision in CHARGE_DECISIONS else "payment_due"
    return {"charge_decision": d,
            "waiver_reason": ((waiver_reason or "").strip() or None) if d == "waive_off" else None}


@router.post("/returns/new")
async def process_return(
    request: Request,
    barcode: str = Form(...),
    reason: str = Form(""),
    condition_on_return: str = Form(""),
    action_taken: str = Form("restock"),
    refund_amount: str = Form("0"),
    notes: str = Form(""),
    return_type: str = Form("customer"),
    replace_now: str = Form("no"),
    replace_tag: str = Form(""),
    complaint_text: str = Form(None),
    return_received_by: str = Form(""),
    charge_decision: str = Form(""),
    waiver_reason: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
    _perm: User = Depends(require_module_perm("returns", "add")),
):
    # Matched case-insensitively — same fix as the CSV bulk tag upload and
    # Replace Now searchbox below: tag numbers get scanned/typed in whatever
    # case, while the stored barcode may differ, so an exact `==` here
    # reported "not found" for tags the searchbox (which uses .ilike()) had
    # just confirmed exist and are sitting in the right stage.
    # Duplicate-case rows exist (e.g. a sold "...L1840" and a trashed
    # "...l1840"): prefer the live row, then the exact spelling (2026-10-17).
    _bc = barcode.strip()
    dev_result = await db.execute(
        select(Device).where(func.upper(Device.barcode) == _bc.upper())
        .order_by(Device.is_trashed.asc(), Device.is_active.desc(),
                  (Device.barcode == _bc).desc(), Device.updated_at.desc().nullslast())
    )
    device = dev_result.scalars().first()
    if not device:
        return await _return_form_response(db, {
            "request": request, "current_user": current_user,
            "error": f"Device {barcode} not found", "sale": None,
        })
    # Return Reason + Complaint Description are mandatory on Internal Tag (2026-11-05, Pankaj)
    if not (reason or "").strip() or not (complaint_text or "").strip():
        return await _return_form_response(db, {
            "request": request, "current_user": current_user, "sale": None,
            "error": "Return Reason and Complaint Description are required.",
        })

    sale_result = await db.execute(
        select(Sale).where(Sale.device_id == device.id)
        .order_by(Sale.sold_at.desc()).limit(1)
    )
    sale = sale_result.scalars().first()
    placeholder_created = False
    if not sale and device.current_stage != DeviceStage.sold:
        # Device was never marked Sold at all — there's genuinely nothing to
        # return against, unlike the sold-with-no-sale-row case handled below.
        return await _return_form_response(db, {
            "request": request, "current_user": current_user,
            "error": "No sale found for this device", "sale": None,
        })
    if not sale:
        # Device shows current_stage == sold with zero Sale rows — it was
        # moved to Sold through a generic stage-mover instead of an actual
        # sale (DROPDOWN_STAGES used to allow this; fixed 2026-09-21, but
        # devices already stuck that way from before the fix still hit this).
        # Per explicit instruction: still process the return/replace rather
        # than block it — attach it to a placeholder Sale with blank customer
        # details (there is no real customer data to carry), so the return
        # (and, if Replace Now is used, the replacement) can still go through.
        sale_num = await _next_sale_number(db)
        last_sold_move = (await db.execute(
            select(StageMovement.moved_at)
            .where(StageMovement.device_id == device.id, StageMovement.to_stage == DeviceStage.sold)
            .order_by(StageMovement.moved_at.desc()).limit(1)
        )).scalar()
        sale = Sale(
            sale_number=sale_num, device_id=device.id, sale_price=Decimal("0"),
            sold_by=current_user.username, sold_at=last_sold_move or app_now(),
            warranty_type="none",
            notes=("Placeholder sale — device was marked Sold with no sale record on "
                   "file; auto-created so this return could be processed."),
        )
        db.add(sale)
        await db.flush()
        placeholder_created = True
        await audit(db, user=current_user, action="RETURN_PLACEHOLDER_SALE_CREATED",
                    table_name="sales", record_id=str(device.id),
                    new_value={"sale_number": sale_num, "reason": "sold stage with no sale record"},
                    request=request)

    # Guard: prevent duplicate return for the same sale. A rejected return
    # doesn't count (2026-11-09): the tag went back to Sold, so the customer
    # can raise a new return later.
    existing_return = (await db.execute(
        select(Return).where(Return.sale_id == sale.id,
                             func.coalesce(Return.approval_status, "pending") != "rejected")
    )).scalars().first()
    if existing_return:
        return await _return_form_response(db, {
            "request": request, "current_user": current_user,
            "error": (f"A return for sale {sale.sale_number} already exists "
                      f"(processed on {existing_return.return_date.strftime('%d %b %Y')}). "
                      "Cannot create a duplicate return."),
            "sale": sale,
        })

    # Mandatory field validation
    if not reason or not reason.strip():
        return await _return_form_response(db, {
            "request": request, "current_user": current_user,
            "error": "Return Reason is required.", "sale": sale,
        })
    if not condition_on_return or not condition_on_return.strip():
        return await _return_form_response(db, {
            "request": request, "current_user": current_user,
            "error": "Condition on Return is required.", "sale": sale,
        })
    received_by = _current_received_by(current_user)   # always the signed-in user (2026-10-29)
    if not received_by:
        return await _return_form_response(db, {
            "request": request, "current_user": current_user,
            "error": "Return Received By is required.", "sale": sale,
        })

    # Replace Now — mark a Ready to Sale device sold at ₹0 as a replacement
    # for the returned tag, using the same customer details as the original
    # sale. Validated (and re-validated, never trusting the client) here,
    # before anything is created, so a bad replacement tag never leaves a
    # half-processed Return behind.
    do_replace = (replace_now or "").strip().lower() == "yes"
    # Admin only (2026-12-17, Pankaj) — the field is shown to admins only;
    # a forged "yes" from anyone else is ignored and the tag goes for repair.
    if do_replace and getattr(current_user.role, "value", current_user.role) != "admin":
        do_replace = False
    replacement_device = None
    if do_replace:
        rtag = (replace_tag or "").strip()
        if not rtag:
            return await _return_form_response(db, {
                "request": request, "current_user": current_user,
                "error": "Select a Tag Number to replace with, or set Replace Now to No.",
                "sale": sale,
            })
        if rtag == barcode:
            return await _return_form_response(db, {
                "request": request, "current_user": current_user,
                "error": "Replacement Tag Number cannot be the same as the returned Tag Number.",
                "sale": sale,
            })
        replacement_device = (await db.execute(
            select(Device).where(func.upper(Device.barcode) == rtag.upper())
            .order_by(Device.is_trashed.asc(), Device.is_active.desc(),
                      (Device.barcode == rtag).desc(), Device.updated_at.desc().nullslast())
        )).scalars().first()
        if not replacement_device:
            return await _return_form_response(db, {
                "request": request, "current_user": current_user,
                "error": f"Replacement device {rtag} not found.", "sale": sale,
            })
        if replacement_device.current_stage != DeviceStage.ready_to_sale:
            return await _return_form_response(db, {
                "request": request, "current_user": current_user,
                "error": (f"Replacement device {rtag} is not in Ready to Sale stage "
                          f"(currently {STAGE_LABELS.get(replacement_device.current_stage, replacement_device.current_stage)})."),
                "sale": sale,
            })

    # Sales Person is recorded only by New Sale / Tag Sale (2026-11-19, Pankaj):
    # the placeholder sale above and the Replace Now sale below get none — the
    # receiver is kept on the return itself (Return Received By).
    # Determine intended re-entry stage (used once approved)
    if action_taken == "scrap":
        reentered_stage = "scrapped"
    else:
        reentered_stage = "iqc"

    # Server-computed warranty status at RMA time — never trust client input
    rtype = return_type if return_type in ("customer", "dealer") else "customer"
    warranty_status = warranty_status_for_sale(sale)

    # Paid Repair (2026-10-29): only an out-of-warranty return is charged —
    # decided here on the server, never from a hidden form field (which used
    # to save the default charge on in-warranty returns too). Same rule as
    # the form's message (/devices/api/brief): out of warranty unless the
    # sale's effective warranty is still active. Amount = Additional Rates ->
    # Default Paid Repair Cost.
    from utils.warranty import effective_warranty_for_sale
    _w = effective_warranty_for_sale(sale)
    paid_repair_amount = None
    if not (_w and _w.get("status") == "active"):
        from utils.price_export import can_add_prices as _cap   # Pricing Add (2026-11-03): default amount without it
        if not _cap(current_user, "returns"):
            refund_amount = ""
        try:
            paid_repair_amount = Decimal(refund_amount) if refund_amount else None
        except Exception:
            paid_repair_amount = None
        if paid_repair_amount is None:
            from models.cost_config import CostConfig
            _row = (await db.execute(select(CostConfig).where(CostConfig.key == "default_paid_repair"))).scalar_one_or_none()
            paid_repair_amount = Decimal(str(_row.value)) if _row else Decimal("1500")
    charge = _charge_fields(paid_repair_amount, charge_decision, waiver_reason)

    # Create return as PENDING — device stage unchanged until manager approves
    ret = Return(
        sale_id=sale.id, device_id=device.id,
        reason=reason or None, condition_on_return=condition_on_return or None,
        action_taken=action_taken or None,
        reentered_stage=reentered_stage,
        processed_by=current_user.username,
        refund_amount=paid_repair_amount,
        **charge,
        notes=notes or None,
        # No approval step (2026-11-21, Pankaj): a return is approved as it is
        # logged — the tag is already in Stock In and goes on through repair.
        approval_status='approved', approved_by=current_user.username, approved_at=app_now(),
        return_type=rtype,
        serial_captured=barcode or None,
        warranty_status=warranty_status,
        complaint_text=complaint_text or None,
        # cn_stage intentionally left unset here — an Internal Tags return
        # does NOT enter the Credit Note pipeline on its own (changed
        # 2026-09-23; it used to, unconditionally, which put every plain
        # repair/replace return on the Credit Note page whether or not a
        # credit note was ever intended for it). Only submitting the Return
        # New page's own Credit Note tab (process_credit_note below) stamps
        # cn_stage — see that function's docstring.
    )
    db.add(ret)

    # Item 6: mark the device as returned (Device Profile "Return Status" → Yes)
    device.return_status = True
    # Tag Return Status (2026-09-22): set immediately at submission, same as
    # return_status above — not gated on manager approval. Replace Now wins
    # over the generic "sent for repair" status when both could apply.
    device.tag_return_status = f"Replaced by {replace_tag.strip()}" if do_replace else "Return for Repair"

    # Device stage: move to Stock In immediately at submission (2026-09-24) —
    # not gated on manager approval like reentered_stage above. A returned
    # tag physically comes back into the warehouse the moment it's logged
    # here, so it showing as still "Sold" on Inventory Manager's Return
    # Stock table (device.current_stage untouched until approve_return)
    # misrepresented where the tag actually is. Approval still moves it
    # further, into IQC or Scrapped (reentered_stage, approve_return above) —
    # this only fixes the immediate landing stage, not the approval gate.
    prev_stage = device.current_stage
    prev_mv = (await db.execute(
        select(StageMovement)
        .where(StageMovement.device_id == device.id,
               StageMovement.to_stage  == prev_stage,
               StageMovement.exited_at == None)
        .order_by(StageMovement.moved_at.desc())
    )).scalars().first()
    if prev_mv:
        prev_mv.exited_at = app_now()
    device.current_stage = DeviceStage.stock_in
    device.updated_at = app_now()
    db.add(StageMovement(device_id=device.id, from_stage=prev_stage, to_stage=DeviceStage.stock_in,
                         moved_by=current_user.username,
                         notes="Internal Tag return submitted — back in Stock In pending approval"))
    await ensure_stage_location(db, device, DeviceStage.stock_in, current_user)
    # Straight to RMA Devices (2026-11-27, Pankaj): a return for repair lands
    # on RMA Devices (unassigned, Pick This) as Repair Pending. A tag replaced
    # at return time is our stock again and stays in Stock In.
    if not do_replace and action_taken != "scrap":
        from routers.stock import _move_device_to_rma
        await _move_device_to_rma(db, device, current_user)

    await audit(db, user=current_user, action="RETURN_SUBMITTED",
                table_name="returns", record_id=str(device.id),
                new_value={"sale": sale.sale_number, "reason": reason,
                           "action": action_taken, "approval_status": "approved",
                           "return_type": rtype, "warranty_status": warranty_status,
                           "complaint_text": complaint_text or None,
                           "return_received_by": received_by,
                           "paid_repair": str(paid_repair_amount) if paid_repair_amount else None,
                           "charge_decision": charge["charge_decision"],
                           "waiver_reason": charge["waiver_reason"]},
                request=request)

    if do_replace and replacement_device is not None:
        sale_num = await _next_sale_number(db)
        replacement_sale = Sale(
            sale_number=sale_num, device_id=replacement_device.id, sale_price=Decimal("0"),
            customer_name=sale.customer_name, customer_phone=sale.customer_phone,
            customer_address=sale.customer_address, sold_by=current_user.username,
            sold_at=app_now(), warranty_type="none",
            notes=f"Replacement for returned tag {barcode}",
        )
        db.add(replacement_sale)
        prev_stage = replacement_device.current_stage
        replacement_device.current_stage = DeviceStage.sold
        replacement_device.updated_at = app_now()
        # Reuses the existing Device.replaced field (no new schema needed) —
        # same field routers/stock.py and routers/repair.py already use for
        # "Replaced by/from <tag>"; "Replaced with " here is this page's own
        # prefix and is what the Returns list badge matches on.
        replacement_device.replaced = f"Replaced with {barcode}"
        # The replacing tag carries the customer's invoice (2026-10-21) — the
        # Invoice Number the returned tag was sold on. The ₹0 replacement
        # Sale itself stays without one so the invoice isn't counted twice.
        _cust_inv = (sale.invoice_no or "").strip()
        if not _cust_inv:
            # The returned sale has no invoice (e.g. an internal ₹0 sale):
            # use the customer tag's latest sale that has one.
            _cust_inv = ((await db.execute(
                select(Sale.invoice_no).where(
                    Sale.device_id == device.id,
                    func.coalesce(func.trim(Sale.invoice_no), "") != "")
                .order_by(Sale.sold_at.desc()).limit(1)
            )).scalar_one_or_none() or "").strip()
        _prev_repl_inv = replacement_device.invoice_number
        if _cust_inv:
            await _remember_grn_stock(db, [replacement_device.id])
            replacement_device.invoice_number = _cust_inv
        db.add(StageMovement(device_id=replacement_device.id, from_stage=prev_stage,
                             to_stage=DeviceStage.sold, moved_by=current_user.username,
                             notes=f"Replacement sale for returned tag {barcode} — {sale_num}"))
        await audit(db, user=current_user, action="RETURN_REPLACEMENT_SOLD",
                    table_name="devices", record_id=str(replacement_device.id),
                    old_value=({"invoice_number": _prev_repl_inv} if _cust_inv else None),
                    new_value={"replaced_with": barcode, "sale_number": sale_num,
                               **({"invoice_number": _cust_inv} if _cust_inv else {})},
                    request=request)

    await db.commit()
    return RedirectResponse(url="/returns?success=Return+submitted+for+manager+approval",
                            status_code=302)


_EXTERNAL_RETURNS_LOT_NUMBER = "EXT-RETURNS"


_CUST_LOT_NUMBER = "CUST"


async def _get_or_create_cust_lot(db: AsyncSession) -> Lot:
    """Lot "CUST" (2026-11-05, Pankaj): where new External Tag returns are
    created (was EXT-RETURNS). Uses the existing CUST lot; creates it the same
    way as EXT-RETURNS if a server doesn't have one."""
    lot = (await db.execute(select(Lot).where(Lot.lot_number == _CUST_LOT_NUMBER))).scalars().first()
    if not lot:
        lot = Lot(lot_number=_CUST_LOT_NUMBER, supplier_name="Customer Returns",
                  buying_price=Decimal("0"), qty=0, purchase_date=app_now())
        db.add(lot)
        await db.flush()
    return lot


async def _get_or_create_external_returns_lot(db: AsyncSession) -> Lot:
    """A dedicated, clearly-labelled Lot for devices created via the
    External Tag return form, so they never get mixed into a real sourcing
    lot's records. Lot.lot_number/supplier_name are its only required
    fields."""
    lot = (await db.execute(
        select(Lot).where(Lot.lot_number == _EXTERNAL_RETURNS_LOT_NUMBER)
    )).scalar_one_or_none()
    if not lot:
        # buying_price/qty/purchase_date are NOT NULL on Lot even though they
        # mean nothing for a lot that only exists to hold external-return
        # tags — 0/0/now() rather than leaving them unset.
        lot = Lot(lot_number=_EXTERNAL_RETURNS_LOT_NUMBER, supplier_name="External / Walk-in Returns",
                  buying_price=Decimal("0"), qty=0, purchase_date=app_now())
        db.add(lot)
        await db.flush()
    return lot


@router.post("/returns/new/external")
async def process_external_return(
    request: Request,
    entity: str = Form(""),
    customer_name: str = Form(""),
    customer_phone: str = Form(""),
    customer_email: str = Form(""),
    customer_address: str = Form(""),
    reason: str = Form(""),
    condition_on_return: str = Form(""),
    tag_number: str = Form(...),
    serial_number: str = Form(""),
    make: str = Form(""),
    model: str = Form(""),
    quantity: str = Form("1"),
    paid_repair: str = Form("0"),
    notes: str = Form(""),
    complaint_text: str = Form(""),          # External Tag "Complaint" (2026-11-05; was Notes)
    cpu: str = Form(""),                     # specs, required (2026-11-05) — "0" when dead
    generation: str = Form(""),
    ram: str = Form(""),
    storage: str = Form(""),
    return_received_by: str = Form(""),
    charge_decision: str = Form(""),
    waiver_reason: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
    _perm: User = Depends(require_module_perm("returns", "add")),
):
    """"External Tag" tab of Product Return New — a walk-in/external item
    with no prior Sale in this system (unlike the "Internal Tags" tab's
    process_return, which requires one). Return.sale_id is NOT NULL, so a
    placeholder Sale (sale_price=0, clearly noted) is created rather than
    loosening that constraint — keeps /returns' existing list/approval
    queries, both inner-joined to Sale, working unchanged for these too.

    Reuses (or creates) the Device by Tag Number and sets return_status=True
    on it, which is the ONLY thing Inventory Manager's Return Stock table
    (routers/stock.py stock_in_list) requires — so this submission surfaces
    there automatically, same as any Internal return once approved.
    """
    tag_number = tag_number.strip()
    if not tag_number:
        return await _return_form_response(db, {
            "request": request, "current_user": current_user, "sale": None,
            "active_tab": "external", "error": "Tag Number is required.",
        })
    if not reason.strip() or not condition_on_return.strip():
        return await _return_form_response(db, {
            "request": request, "current_user": current_user, "sale": None,
            "active_tab": "external", "error": "Return Reason and Condition on Return are required.",
        })
    if not all(v.strip() for v in (cpu, generation, ram, storage)):   # mandatory (2026-11-05)
        return await _return_form_response(db, {
            "request": request, "current_user": current_user, "sale": None,
            "active_tab": "external", "error": "CPU, CPU Gen, RAM and Storage are required (enter 0 if the device is dead).",
        })
    if not complaint_text.strip():                       # mandatory (2026-11-05, Pankaj)
        return await _return_form_response(db, {
            "request": request, "current_user": current_user, "sale": None,
            "active_tab": "external", "error": "Complaint Description is required.",
        })
    received_by = _current_received_by(current_user)   # always the signed-in user (2026-10-29)
    if not received_by:
        return await _return_form_response(db, {
            "request": request, "current_user": current_user, "sale": None,
            "active_tab": "external", "error": "Return Received By is required.",
        })

    device = (await db.execute(select(Device).where(Device.barcode == tag_number))).scalar_one_or_none()
    if not device:
        # New tag (2026-11-05, Pankaj): created from the form in Lot CUST, with
        # its IQC record, then moved IQC -> Stock In like any IQC'd tag — so it
        # lands in Return Stock at Stock In (Only Stock In / Move to L1/L2).
        import re as _re
        from models.iqc_inspection import IQCInspection

        def _gb(v):
            m = _re.search(r"\d+", v or "")
            return int(m.group()) if m else None
        lot = await _get_or_create_cust_lot(db)
        # External Partner Test can't be chosen on the return form (2026-12-21,
        # Pankaj): its tags are hidden from every list, so the return would vanish.
        from models.master import EXTERNAL_PARTNER_TEST_ENTITY as _ETP
        if entity.strip() == _ETP:
            raise HTTPException(400, "External Partner Test can't be chosen for a customer return")
        device = Device(
            barcode=tag_number, lot_id=lot.id, brand=make.strip() or None, model=model.strip() or None,
            serial_no=serial_number.strip() or None, entity=entity.strip() or None,
            cpu=cpu.strip()[:100], generation=generation.strip()[:50],
            total_ram_size=ram.strip()[:50], ram_gb=_gb(ram),
            total_hdd_size=storage.strip()[:50], storage_gb=_gb(storage),
            current_stage=DeviceStage.iqc, is_active=True,
        )
        db.add(device)
        await db.flush()
        db.add(StageMovement(device_id=device.id, from_stage=None, to_stage=DeviceStage.iqc,
                             moved_by=current_user.username, notes="External Tag return — new tag, IQC entry"))
        db.add(IQCInspection(device_id=device.id))
        device.current_stage = DeviceStage.stock_in
        device.updated_at = app_now()
        db.add(StageMovement(device_id=device.id, from_stage=DeviceStage.iqc, to_stage=DeviceStage.stock_in,
                             moved_by=current_user.username,
                             notes="External Tag return submitted — back in Stock In"))
        await ensure_stage_location(db, device, DeviceStage.stock_in, current_user)
    elif device.current_stage != DeviceStage.stock_in:
        # A tag already in the system comes back to Stock In (2026-10-30),
        # same as a Customer / Internal Tag return (process_return) — it
        # used to keep its stage (often Sold) though it is physically back.
        prev_stage = device.current_stage
        prev_mv = (await db.execute(
            select(StageMovement)
            .where(StageMovement.device_id == device.id,
                   StageMovement.to_stage == prev_stage,
                   StageMovement.exited_at == None)  # noqa: E711
            .order_by(StageMovement.moved_at.desc())
        )).scalars().first()
        if prev_mv:
            prev_mv.exited_at = app_now()
        device.current_stage = DeviceStage.stock_in
        device.updated_at = app_now()
        db.add(StageMovement(device_id=device.id, from_stage=prev_stage, to_stage=DeviceStage.stock_in,
                             moved_by=current_user.username,
                             notes="External Tag return submitted — back in Stock In"))
        await ensure_stage_location(db, device, DeviceStage.stock_in, current_user)

    try:
        qty = max(1, int(quantity))
    except (TypeError, ValueError):
        qty = 1
    from utils.price_export import can_add_prices as _cap   # Pricing Add (2026-11-03)
    if not _cap(current_user, "returns") and paid_repair:
        # Not the role's to set: the Additional Rates default applies instead.
        from models.cost_config import CostConfig as _CC
        _row = (await db.execute(select(_CC).where(_CC.key == "default_paid_repair"))).scalar_one_or_none()
        paid_repair = str(_row.value) if _row else "1500"
    try:
        paid_repair_amount = Decimal(paid_repair) if paid_repair else Decimal("0")
    except Exception:
        paid_repair_amount = Decimal("0")

    from utils.sales_person import EXTERNAL_RETURN_SALE_NOTE
    sale_num = await _next_sale_number(db)
    placeholder_sale = Sale(
        sale_number=sale_num, device_id=device.id, sale_price=Decimal("0"),
        customer_name=customer_name.strip() or None, customer_phone=customer_phone.strip() or None,
        customer_address=customer_address.strip() or None, payment_mode=None,
        sold_by=current_user.username, sold_at=app_now(), warranty_type="none",
        notes=EXTERNAL_RETURN_SALE_NOTE + ", no prior sale in system",   # no Sales Person (2026-11-19)
    )
    db.add(placeholder_sale)
    await db.flush()

    ret = Return(
        sale_id=placeholder_sale.id, device_id=device.id,
        reason=reason.strip() or None, condition_on_return=condition_on_return.strip() or None,
        action_taken="restock", reentered_stage="iqc",
        processed_by=current_user.username,
        refund_amount=paid_repair_amount,
        **_charge_fields(paid_repair_amount, charge_decision, waiver_reason),
        notes=(f"Qty: {qty}. {notes.strip()}" if notes.strip() else f"Qty: {qty}"),
        # No approval step (2026-11-21): approved as logged.
        approval_status="approved", approved_by=current_user.username, approved_at=app_now(),
        return_type="customer",
        serial_captured=serial_number.strip() or None,
        warranty_status="no_warranty",
        customer_email=customer_email.strip() or None,
        complaint_text=complaint_text.strip() or None,
    )
    db.add(ret)
    device.return_status = True
    # Straight to RMA Devices (2026-11-27, Pankaj), as Internal Tag returns.
    from routers.stock import _move_device_to_rma
    await _move_device_to_rma(db, device, current_user)

    await audit(db, user=current_user, action="EXTERNAL_RETURN_SUBMITTED",
                table_name="returns", record_id=str(device.id),
                new_value={"tag_number": tag_number, "reason": reason, "quantity": qty,
                           "paid_repair": str(paid_repair_amount), "approval_status": "approved",
                           "return_received_by": received_by,
                           "charge_decision": ret.charge_decision, "waiver_reason": ret.waiver_reason},
                request=request)
    await db.commit()
    return RedirectResponse(url="/returns?success=External+return+submitted+for+manager+approval",
                            status_code=302)


@router.get("/returns/new/credit-note/lookup")
async def credit_note_lookup(barcode: str, db: AsyncSession = Depends(get_db),
                             current_user: User = Depends(allowed)):
    """Credit Note tab's multi-tag search/add — looks up a scanned Tag
    Number by Device only. No longer requires an existing Return row (i.e.
    no longer requires the tag to have come through an Internal Tag return
    at some point — changed 2026-09-24: Credit Note is its own independent
    workflow, not something that should be gated on Internal Tags). If this
    device has no Return on file yet, process_credit_note (below) creates
    one at submit time — same placeholder-Sale pattern the External Tag tab
    already uses for a tag with no prior Sale in the system. This lookup
    stays read-only either way.

    Still not gated on cn_stage already being set (2026-09-23) — entering
    the Credit Note pipeline is this tab's own job, done on submit, not
    something Internal Tags does on its own."""
    from fastapi.responses import JSONResponse
    bc = (barcode or "").strip()
    if not bc:
        return JSONResponse({"found": False})
    device = (await db.execute(
        select(Device).where(func.upper(Device.barcode) == bc.upper())
    )).scalars().first()
    if not device:
        return JSONResponse({"found": False, "error": f"Device {bc} not found"})
    ret = (await db.execute(
        select(Return).where(Return.device_id == device.id)
        .order_by(Return.return_date.desc()).limit(1)
    )).scalars().first()
    return JSONResponse({
        "found": True, "barcode": device.barcode,
        "model": f"{device.brand or ''} {device.model or ''}".strip() or "—",
        "cn_stage": (ret.cn_stage if ret else None) or "Not yet in Credit Note pipeline",
    })


@router.post("/returns/new/credit-note")
async def process_credit_note(
    request: Request,
    barcode: list[str] = Form(...),
    debit_note_number: str = Form(...),
    debit_note_amount: str = Form(""),
    sender_name: str = Form(""),
    sender_phone: str = Form(""),
    sender_email: str = Form(""),
    return_received_by: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
    _perm: User = Depends(require_module_perm("returns", "add")),
):
    """Return New page's "Credit Note" tab — the ONLY place a Return row
    enters the Credit Note pipeline (changed 2026-09-23; Internal Tags used
    to do this unconditionally on every return — see process_return's
    comment). Bulk-stamps Debit Note Number/Amount and Sender Details onto
    every selected tag's existing Return record (created when the tag was
    first returned via Internal Tags) and sets cn_stage to the pipeline's
    first stage if it isn't already in it — `or` rather than an
    unconditional overwrite, so re-submitting this form for a tag already
    further along (e.g. at "Verify Payment") never regresses it back to
    "Return Received". Advancing PAST the first stage is still only the
    Credit Note page's own Action column, one stage at a time (see
    credit_note_advance). Also stamps Device.tag_return_status to
    "Return for Credit Note" (2026-09-24) — the one place that value comes
    from, distinct from Internal Tags' own "Return for Repair" / "Replaced
    by <tag>" (process_return above)."""
    codes = [b.strip() for b in barcode if b and b.strip()]
    dn = debit_note_number.strip()
    if not codes or not dn:
        return RedirectResponse(
            url="/returns/new?active_tab=credit&error=Select+at+least+one+Tag+Number+and+enter+a+Debit+Note+Number",
            status_code=302)
    received_by = _current_received_by(current_user)   # always the signed-in user (2026-10-29)
    if not received_by:
        return RedirectResponse(
            url="/returns/new?active_tab=credit&error=Return+Received+By+is+required", status_code=302)
    from utils.price_export import can_add_prices as _cap   # Pricing Add (2026-11-03)
    if not _cap(current_user, "returns"):
        debit_note_amount = ""
    try:
        amount = Decimal(debit_note_amount) if debit_note_amount.strip() else None
    except Exception:
        return RedirectResponse(
            url="/returns/new?active_tab=credit&error=Invalid+Debit+Note+Amount", status_code=302)

    # Exact Tag Number first; ignoring letter case only when that finds exactly
    # one device (2026-10-22) — "4430110426L0274" and "4430110426l0274" are
    # two devices, and one credit note entry used to hit both.
    devices = []
    for code in dict.fromkeys(codes):
        exact = (await db.execute(select(Device).where(Device.barcode == code))).scalars().first()
        if exact is None:
            ci = (await db.execute(select(Device).where(
                func.upper(Device.barcode) == code.upper()).limit(2))).scalars().all()
            exact = ci[0] if len(ci) == 1 else None
        if exact is not None and exact not in devices:
            devices.append(exact)
    updated = 0
    for device in devices:
        ret = (await db.execute(
            select(Return).where(Return.device_id == device.id)
            .order_by(Return.return_date.desc()).limit(1)
        )).scalars().first()
        if not ret:
            # No Internal Tag return on file for this device — Credit Note
            # is independent of that flow (2026-09-24), so create the
            # underlying Return record here instead of skipping the tag.
            # No sale yet (2026-10-22, Return.sale_id now optional): the ₹0
            # Credit Note sale is created at "Payment Invoice Done".
            ret = Return(
                sale_id=None, device_id=device.id,
                processed_by=current_user.username,
                serial_captured=device.barcode,
                notes="Auto-created for Credit Note — no prior Internal Tag return on file.",
            )
            db.add(ret)
            await db.flush()
            device.return_status = True
        ret.cn_stage = ret.cn_stage or CN_STAGES[0]
        ret.debit_note_number = dn
        ret.debit_note_amount = amount
        ret.customer_name = sender_name.strip() or None
        ret.customer_phone = sender_phone.strip() or None
        ret.customer_email = sender_email.strip() or None
        device.tag_return_status = "Return for Credit Note"
        updated += 1

    await audit(db, user=current_user, action="CREDIT_NOTE_DEBIT_NOTE_SET",
                table_name="returns", record_id=",".join(codes),
                new_value={"barcodes": codes, "debit_note_number": dn,
                           "debit_note_amount": str(amount) if amount is not None else None,
                           "sender_name": sender_name.strip() or None,
                           "return_received_by": received_by,
                           "tags_updated": updated},
                request=request)
    await db.commit()
    return RedirectResponse(
        url=f"/returns/new?active_tab=credit&success={updated}+tag(s)+updated", status_code=302)


# ── Credit Note page: every Internal Tag return, tracked through CN_STAGES ────

async def _credit_note_query_base(db: AsyncSession):
    """Every Return row currently in the Credit Note pipeline, joined for
    display — shared by the page's row query and its filter-dropdown /
    tile-count option builders so they never see a different row set."""
    return (
        select(Return, Device, Lot.lot_number, Sale.id, Sale.sale_number, Sale.sold_at)
        .join(Device, Return.device_id == Device.id)
        .join(Lot, Device.lot_id == Lot.id, isouter=True)
        .join(Sale, Return.sale_id == Sale.id, isouter=True)
        .where(Return.cn_stage.isnot(None))
    )


@router.get("/credit-note", response_class=HTMLResponse)
async def credit_note_page(
    request: Request,
    q: str = "", lot_number: str = "", sub_lot_number: str = "", tag_return_status: str = "",
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_module_perm("credit_note")),
):
    base = await _credit_note_query_base(db)
    all_rows = (await db.execute(base.order_by(Return.return_date.desc()))).all()

    # Tile counts and filter-dropdown options are built from the full,
    # unfiltered pipeline — they describe the whole workflow, not just
    # whatever the current filter happens to show.
    stage_counts = {s: 0 for s in CN_STAGES}
    lot_number_options, sub_lot_number_options, tag_return_status_options = set(), set(), set()
    for ret, device, lot_num, sale_id, sale_num, sold_at in all_rows:
        if ret.cn_stage in stage_counts:
            stage_counts[ret.cn_stage] += 1
        if lot_num:
            lot_number_options.add(lot_num)
        if device.sub_lot_number:
            sub_lot_number_options.add(device.sub_lot_number)
        if device.tag_return_status:
            tag_return_status_options.add(device.tag_return_status)

    rows = all_rows
    if q:
        ql = q.strip().lower()
        rows = [r for r in rows if
                ql in (r[1].barcode or "").lower() or ql in (r[4] or "").lower()
                or ql in (r[0].payment_invoice or "").lower()]
    if lot_number:
        rows = [r for r in rows if r[2] == lot_number]
    if sub_lot_number:
        rows = [r for r in rows if r[1].sub_lot_number == sub_lot_number]
    if tag_return_status:
        rows = [r for r in rows if r[1].tag_return_status == tag_return_status]

    credit_note_rows = []
    for ret, device, lot_num, sale_id, sale_num, sold_at in rows:
        idx = CN_STAGES.index(ret.cn_stage) if ret.cn_stage in CN_STAGES else -1
        has_next = 0 <= idx < len(CN_STAGES) - 1
        credit_note_rows.append({
            "return_id": str(ret.id), "device": device, "ret": ret, "lot_number": lot_num,
            "sale_id": str(sale_id) if sale_id else None, "sale_number": sale_num, "sale_date": sold_at,
            "next_stage": CN_STAGES[idx + 1] if has_next else None,
            "action_label": CN_STAGE_ACTION_LABELS.get(idx, CN_STAGES[idx + 1] if has_next else None),
        })

    return templates.TemplateResponse("sales/credit_note.html", {
        "request": request, "current_user": current_user,
        "credit_note_rows": credit_note_rows,
        "stage_counts": stage_counts, "cn_stages": CN_STAGES,
        "lot_number_options": sorted(lot_number_options),
        "sub_lot_number_options": sorted(sub_lot_number_options),
        "tag_return_status_options": sorted(tag_return_status_options),
        "q": q, "f_lot_number": lot_number, "f_sub_lot_number": sub_lot_number,
        "f_tag_return_status": tag_return_status,
        "success": request.query_params.get("success"),
        "error": request.query_params.get("error"),
    })


def _try_advance_return(ret: Return, payment_invoice: str = "") -> str | None:
    """Advance one Return to its next CN_STAGES entry, in place. Returns
    None on success, or a short human-readable reason it couldn't advance.
    Shared by the single-row Action-column advance and Bulk Verify below,
    so a bulk run can report exactly which rows it skipped and why instead
    of silently dropping them."""
    if ret.cn_stage not in CN_STAGES:
        return "not in Credit Note pipeline"
    idx = CN_STAGES.index(ret.cn_stage)
    if idx >= len(CN_STAGES) - 1:
        return "already at final stage"
    next_stage = CN_STAGES[idx + 1]
    if next_stage == "Debit Note Verified" and not ret.debit_note_number:
        return "Debit Note Number not set (Return New page's Credit Note tab)"
    if next_stage == "Payment Invoice Done":
        pi = payment_invoice.strip()
        if not pi:
            return "Payment Invoice required for this step"
        ret.payment_invoice = pi
    ret.cn_stage = next_stage
    return None


async def _cn_close_return_flag(db, ret: Return) -> None:
    """CN Complete (2026-11-05, Pankaj): the credit note is finished, so the
    tag's profile no longer shows an open return — clear the flag."""
    device = (await db.execute(select(Device).where(Device.id == ret.device_id))).scalar_one_or_none()
    if device and device.return_status:
        device.return_status = False


async def _reset_device_return_flags_if_orphaned(db: AsyncSession, device_id) -> None:
    """After deleting a Return row, clear Device.return_status/
    tag_return_status IF this was the device's last remaining Return —
    otherwise those flags describe a record that no longer exists (the
    device would keep showing "Return for Credit Note" on its profile and
    the Production Manager "Tags Returned" tile forever). A device can carry
    more than one Return over its life (return → resold → returned again),
    so only clear when none are left."""
    remaining = (await db.execute(
        select(Return.id).where(Return.device_id == device_id).limit(1)
    )).scalar_one_or_none()
    if remaining:
        return
    device = (await db.execute(select(Device).where(Device.id == device_id))).scalar_one_or_none()
    if device:
        device.return_status = False
        device.tag_return_status = None


from utils.sales_person import CREDIT_NOTE_SALE_NOTE as _CN_PLACEHOLDER_NOTE  # noqa: E402


async def _cn_complete_old_tag(db, ret: Return, current_user, request) -> str | None:
    """Payment Invoice Done (2026-10-22, option A): the customer's returned
    device has been re-entered as a new "CN<tag>" tag, so the OLD tag leaves
    stock — marked Sold with a ₹0 sale (Payment Mode "Credit Note", Invoice =
    the Payment Invoice number). Uses the credit note's ₹0 placeholder sale
    if it has one (older records), else creates the ₹0 sale and links it to
    the credit note when it had none. A real, priced earlier sale is never
    changed. A tag already Sold is left alone. Returns the sale number."""
    device = await db.get(Device, ret.device_id)
    if device is None or device.current_stage == DeviceStage.sold:
        return None
    sale = await db.get(Sale, ret.sale_id) if ret.sale_id else None
    reuse = (sale is not None and (sale.sale_price or 0) == 0
             and (sale.notes or "").startswith(_CN_PLACEHOLDER_NOTE))
    if reuse:
        sale.sold_at = app_now()       # the sale happens now, not on entry
    if not reuse:
        from models.company import Company
        company = None
        if device.entity:
            company = (await db.execute(select(Company).where(
                Company.is_active == True, Company.company_entity == device.entity)
                .order_by(Company.created_at))).scalars().first()
        sale = Sale(
            sale_number=await _next_sale_number(db), device_id=device.id, sale_price=Decimal("0"),
            sold_by=current_user.username, sold_at=app_now(), warranty_type="none",
            notes=f"Credit Note — Payment Invoice Done; tag replaced by CN{device.barcode}; ₹0 sale so the old tag leaves stock.",
            company_id=company.id if company else None,
            company_name=company.company_name if company else None,
            company_address=company.company_address if company else None,
            company_gstin=company.company_gstin if company else None,
            company_state=company.company_state if company else None,
            company_state_code=company.company_state_code if company else None,
            company_phone=company.company_phone if company else None,
            company_email=company.company_email if company else None,
        )
        db.add(sale)
        await db.flush()
        if ret.sale_id is None:
            ret.sale_id = sale.id      # the credit note's own sale from now on
    # Sales Report's Invoice Number column shows the replacement tag, CN<old tag>.
    if not (sale.invoice_no or "").strip():
        sale.invoice_no = f"CN{device.barcode}"[:50]
    # Sales page / Sales Report export (2026-10-22, on request): Invoice = the
    # credit note's Payment Invoice number, Payment Mode = "Credit Note".
    if (ret.payment_invoice or "").strip():
        sale.invoice_no = ret.payment_invoice.strip()[:50]
    sale.payment_mode = "Credit Note"
    prev = device.current_stage
    # Close what the old tag still has open, like any other move off a stage.
    from routers.repair import _close_open_movement, _close_l1l2_work_orders
    await _close_open_movement(db, device)
    if prev in (DeviceStage.l1, DeviceStage.l2):
        await _close_l1l2_work_orders(db, device.id)
    elif prev == DeviceStage.l3:
        from sqlalchemy import update as sa_update
        from models.work_order import WorkOrder
        await db.execute(sa_update(WorkOrder).where(
            WorkOrder.device_id == device.id, WorkOrder.work_id.like("L3L4-%"),
            wo_open()).values(status="completed", completed_at=app_now()))
    device.current_stage = DeviceStage.sold
    device.updated_at = app_now()
    db.add(StageMovement(device_id=device.id, from_stage=prev, to_stage=DeviceStage.sold,
                         moved_by=current_user.username,
                         notes=f"Credit Note complete ({sale.sale_number}) — replaced by CN{device.barcode}"))
    await audit(db, user=current_user, action="CREDIT_NOTE_OLD_TAG_SOLD",
                table_name="devices", record_id=str(device.id),
                old_value={"stage": getattr(prev, "value", prev)},
                new_value={"stage": "sold", "sale_number": sale.sale_number, "sale_reused": reuse,
                           "barcode": device.barcode}, request=request)
    return sale.sale_number


async def _cn_complete_pending(db):
    """Credit notes at Payment Invoice Done or later whose old tag is still not Sold."""
    done_stages = CN_STAGES[CN_STAGES.index("Payment Invoice Done"):]
    rows = (await db.execute(
        select(Return, Device).join(Device, Return.device_id == Device.id)
        .where(Return.cn_stage.in_(done_stages), Device.current_stage != DeviceStage.sold)
    )).all()
    return rows


@router.get("/credit-note/complete-old-tags")
async def cn_complete_old_tags_preview(db: AsyncSession = Depends(get_db),
                                       current_user: User = Depends(require_roles(UserRole.admin))):
    """Read-only: credit notes at Payment Invoice Done or later whose old tag is still in stock."""
    from fastapi.responses import JSONResponse
    rows = await _cn_complete_pending(db)
    return JSONResponse({"count": len(rows), "tags": [
        {"barcode": d.barcode, "stage": STAGE_LABELS.get(d.current_stage, d.current_stage.value),
         "debit_note": r.debit_note_number} for r, d in rows]})


@router.post("/credit-note/complete-old-tags")
async def cn_complete_old_tags_apply(request: Request, db: AsyncSession = Depends(get_db),
                                     current_user: User = Depends(require_roles(UserRole.admin))):
    """One-time catch-up for credit notes past Payment Invoice Done before
    2026-10-22: mark each one's old tag Sold at ₹0, exactly as Payment
    Invoice Done now does."""
    from fastapi.responses import JSONResponse
    done = []
    for ret, d in await _cn_complete_pending(db):
        sale_no = await _cn_complete_old_tag(db, ret, current_user, request)
        if sale_no:
            done.append({"barcode": d.barcode, "sale_number": sale_no})
    await db.commit()
    return JSONResponse({"ok": True, "marked_sold": done})


@router.post("/credit-note/{return_id}/advance")
async def credit_note_advance(
    request: Request,
    return_id: str,
    payment_invoice: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_module_perm("credit_note", "edit")),
):
    """Credit Note page's Action column — moves one record to the next
    CN_STAGES entry. The Payment Invoice Done transition specifically
    requires a Payment Invoice value, since that's the one stage with its
    own stored field; every other transition is a plain advance."""
    try:
        rid = _uuid.UUID(return_id)
    except ValueError:
        raise HTTPException(404)
    ret = (await db.execute(select(Return).where(Return.id == rid))).scalar_one_or_none()
    if not ret:
        return RedirectResponse(url="/credit-note?error=Credit+Note+record+not+found", status_code=302)
    reason = _try_advance_return(ret, payment_invoice)
    if reason:
        return RedirectResponse(url=f"/credit-note?error={quote_plus(reason.capitalize())}", status_code=302)
    next_stage = ret.cn_stage
    await audit(db, user=current_user, action="CREDIT_NOTE_STAGE_ADVANCED",
                table_name="returns", record_id=str(ret.id),
                new_value={"cn_stage": next_stage}, request=request)
    sold_note = ""
    if next_stage == "CN Complete":
        await _cn_close_return_flag(db, ret)
    if next_stage == "Payment Invoice Done":
        sale_no = await _cn_complete_old_tag(db, ret, current_user, request)
        if sale_no:
            sold_note = f" — old tag {ret.serial_captured or ''} marked Sold (₹0, {sale_no})"
    await db.commit()
    return RedirectResponse(
        url=f"/credit-note?success={quote_plus('Marked ' + next_stage + sold_note)}", status_code=302)


@router.post("/credit-note/{return_id}/delete")
async def credit_note_delete(
    request: Request,
    return_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_module_perm("credit_note", "edit")),
):
    """Credit Note page's per-row Delete — permanently removes the Return
    record (per explicit instruction: a hard delete, not just exiting the
    Credit Note pipeline). Also drops it out of Inventory Manager's Return
    Stock table (that table inner-joins Return, so it can't show a device
    with none left) and, if no other Return remains for the device, clears
    the now-stale return_status/tag_return_status flags."""
    try:
        rid = _uuid.UUID(return_id)
    except ValueError:
        raise HTTPException(404)
    ret = (await db.execute(select(Return).where(Return.id == rid))).scalar_one_or_none()
    if not ret:
        return RedirectResponse(url="/credit-note?error=Credit+Note+record+not+found", status_code=302)
    device_id, barcode = ret.device_id, ret.serial_captured
    await audit(db, user=current_user, action="CREDIT_NOTE_RETURN_DELETED",
                table_name="returns", record_id=str(ret.id),
                old_value={"cn_stage": ret.cn_stage, "debit_note_number": ret.debit_note_number,
                           "barcode": barcode},
                request=request)
    await db.delete(ret)
    await db.flush()
    await _reset_device_return_flags_if_orphaned(db, device_id)
    await db.commit()
    return RedirectResponse(url="/credit-note?success=Return+record+deleted", status_code=302)


@router.post("/credit-note/bulk-delete")
async def credit_note_bulk_delete(
    request: Request,
    return_id: list[str] = Form(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_module_perm("credit_note", "edit")),
):
    """Credit Note page's Bulk Delete — same permanent-delete semantics as
    the single-row action above, applied to every checked row."""
    ids = []
    for r in return_id:
        try:
            ids.append(_uuid.UUID(r))
        except ValueError:
            continue
    if not ids:
        return RedirectResponse(url="/credit-note?error=Select+at+least+one+row", status_code=302)
    rets = (await db.execute(select(Return).where(Return.id.in_(ids)))).scalars().all()
    device_ids = {r.device_id for r in rets}
    for ret in rets:
        await audit(db, user=current_user, action="CREDIT_NOTE_RETURN_DELETED",
                    table_name="returns", record_id=str(ret.id),
                    old_value={"cn_stage": ret.cn_stage, "debit_note_number": ret.debit_note_number,
                               "barcode": ret.serial_captured},
                    request=request)
        await db.delete(ret)
    await db.flush()
    for device_id in device_ids:
        await _reset_device_return_flags_if_orphaned(db, device_id)
    await db.commit()
    return RedirectResponse(
        url=f"/credit-note?success={len(rets)}+return+record(s)+deleted", status_code=302)


@router.post("/credit-note/bulk-verify")
async def credit_note_bulk_verify(
    request: Request,
    return_id: list[str] = Form(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_module_perm("credit_note", "edit")),
):
    """Credit Note page's Bulk Verify — advances every checked row from ITS
    OWN current cn_stage to the next one (not a single target stage for the
    whole batch — each row's Status column already differs). Rows blocked
    by a missing Debit Note Number, a missing Payment Invoice, or already
    at the final stage are skipped (not partially applied) and counted
    separately, same validation _try_advance_return already enforces for
    the single-row action — a bulk run can't collect one Payment Invoice
    value per row, so any row whose next step is "Payment Invoice Done"
    always lands in the skipped count."""
    ids = []
    for r in return_id:
        try:
            ids.append(_uuid.UUID(r))
        except ValueError:
            continue
    if not ids:
        return RedirectResponse(url="/credit-note?error=Select+at+least+one+row", status_code=302)
    rets = (await db.execute(select(Return).where(Return.id.in_(ids)))).scalars().all()
    advanced, skipped, sold = 0, 0, 0
    for ret in rets:
        reason = _try_advance_return(ret)
        if reason:
            skipped += 1
            continue
        await audit(db, user=current_user, action="CREDIT_NOTE_STAGE_ADVANCED",
                    table_name="returns", record_id=str(ret.id),
                    new_value={"cn_stage": ret.cn_stage}, request=request)
        advanced += 1
        if ret.cn_stage == "CN Complete":
            await _cn_close_return_flag(db, ret)
        if ret.cn_stage == "Payment Invoice Done" and await _cn_complete_old_tag(db, ret, current_user, request):
            sold += 1
    await db.commit()
    msg = f"{advanced}+advanced"
    if sold:
        msg += f",+{sold}+old+tag(s)+marked+Sold+(₹0)"
    if skipped:
        msg += f",+{skipped}+skipped+(needs+Debit+Note+or+Payment+Invoice+set+individually)"
    return RedirectResponse(url=f"/credit-note?success={msg}", status_code=302)


@router.post("/credit-note/export")
async def credit_note_export_selected(
    return_id: list[str] = Form(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_module_perm("credit_note")),
):
    """Credit Note page's Export button — CSV of exactly the checked rows,
    same columns the table shows. Shares the row-selection checkboxes with
    Bulk Verify/Delete (see credit_note.html) — a row at CN Complete has its
    checkbox disabled there, so it can't be selected for this either."""
    ids = []
    for r in return_id:
        try:
            ids.append(_uuid.UUID(r))
        except ValueError:
            continue
    if not ids:
        return RedirectResponse(url="/credit-note?error=Select+at+least+one+row", status_code=302)

    base = await _credit_note_query_base(db)
    rows = (await db.execute(
        base.where(Return.id.in_(ids)).order_by(Return.return_date.desc())
    )).all()

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Tag Number", "Tag Return Status", "Lot Number", "Sub-Lot Number", "Device Price",
                "Sale Date", "Debit Amount", "Debit Number", "Sale Number", "Payment Invoice",
                "Sender Name", "Sender Phone", "Sender Email", "Status"])
    for ret, device, lot_num, sale_id, sale_num, sold_at in rows:
        w.writerow([
            device.barcode, device.tag_return_status or "", lot_num or "", device.sub_lot_number or "",
            f"{device.device_price:.2f}" if device.device_price is not None else "",
            sold_at.strftime("%Y-%m-%d") if sold_at else "",
            f"{ret.debit_note_amount:,.0f}" if ret.debit_note_amount is not None else "",
            ret.debit_note_number or "", sale_num or "", ret.payment_invoice or "",
            ret.customer_name or "", ret.customer_phone or "", ret.customer_email or "",
            ret.cn_stage,
        ])
    buf.seek(0)
    return await _strip_prices(Response(content=buf.getvalue().encode(), media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=credit_note_selected.csv"}),
                               current_user, "credit_note", ["Device Price", "Debit Amount"])


# ── Manager: pending returns list ─────────────────────────────────────────────

MANAGER_ROLES = (UserRole.admin, UserRole.sales_manager)



@router.post("/returns/{return_id}/mark-paid")
async def return_mark_paid(return_id: str, request: Request, payment_reference: str = Form(""),
                           db: AsyncSession = Depends(get_db), current_user: User = Depends(allowed),
                           _perm: User = Depends(require_module_perm("returns", "edit"))):
    """Payment Due Paid Repair -> Paid, with the Invoice / UTR number
    (2026-10-29) — same as Rentals' Mark Paid."""
    try:
        rid = _uuid.UUID(return_id)
    except ValueError:
        raise HTTPException(404, "Return not found")
    ret = (await db.execute(select(Return).where(Return.id == rid))).scalar_one_or_none()
    if not ret:
        raise HTTPException(404, "Return not found")
    ref = (payment_reference or "").strip()
    if ret.charge_decision != "payment_due" or ret.paid_at:
        return RedirectResponse(url="/returns?error=" + quote("This return has no Payment Due to mark paid."),
                                status_code=302)
    if not ref:
        return RedirectResponse(url="/returns?error=" + quote("Enter the Invoice / UTR number."), status_code=302)
    ret.paid_at, ret.paid_by, ret.payment_reference = app_now(), current_user.username, ref[:100]
    await audit(db, user=current_user, action="RETURN_MARK_PAID", table_name="returns",
                record_id=str(ret.id), new_value={"payment_reference": ret.payment_reference,
                                                  "amount": str(ret.refund_amount or 0)}, request=request)
    await db.commit()
    return RedirectResponse(url="/returns?success=" + quote("Paid Repair marked paid."), status_code=302)

@router.get("/returns/pending", response_class=HTMLResponse)
async def pending_returns(request: Request, db: AsyncSession = Depends(get_db),
                          current_user: User = Depends(get_current_user)):
    if current_user.role not in MANAGER_ROLES:
        return RedirectResponse(url="/returns?error=Access+denied", status_code=302)
    result = await db.execute(
        select(Return, Device.barcode, Device.brand, Device.model,
               Sale.sale_price, Sale.sale_number)
        .join(Device, Return.device_id == Device.id)
        .join(Sale, Return.sale_id == Sale.id, isouter=True)
        .where(Return.approval_status == 'pending')
        .order_by(Return.return_date.desc())
    )
    pending = result.all()
    return templates.TemplateResponse("sales/returns_pending.html", {
        "request": request, "pending": pending, "current_user": current_user,
    })


# ── Manager: approve return ───────────────────────────────────────────────────

@router.post("/returns/{return_id}/approve")
async def approve_return(
    request: Request,
    return_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role not in MANAGER_ROLES:
        return RedirectResponse(url="/returns/pending?error=Access+denied", status_code=302)

    ret_result = await db.execute(select(Return).where(Return.id == return_id))
    ret = ret_result.scalar_one_or_none()
    if not ret:
        return RedirectResponse(url="/returns/pending?error=Return+not+found", status_code=302)
    if ret.approval_status != 'pending':
        return RedirectResponse(
            url=f"/returns/pending?error=Return+already+{ret.approval_status}", status_code=302
        )

    # Approved (2026-11-09, Pankaj): the tag stays at Stock In — the Return Stock
    # tab then takes it on (Move to L1/L2, or Only Stock In to complete the
    # return and keep it in stock). It used to move to IQC, which disabled
    # those Return Stock actions. Only a tag still at Sold is moved (to Stock
    # In); a tag already moved on (e.g. to L1/L2) is left where it is.
    dev_result = await db.execute(select(Device).where(Device.id == ret.device_id))
    device = dev_result.scalar_one_or_none()
    to_stage = None
    if device:
        if ret.reentered_stage == "scrapped":
            to_stage = DeviceStage.scrapped
        elif device.current_stage == DeviceStage.sold:
            to_stage = DeviceStage.stock_in
    if device and to_stage is not None and device.current_stage != to_stage:
        prev = device.current_stage
        prev_mv = (await db.execute(
            select(StageMovement)
            .where(StageMovement.device_id == device.id,
                   StageMovement.to_stage  == prev,
                   StageMovement.exited_at == None)
            .order_by(StageMovement.moved_at.desc())
        )).scalars().first()
        if prev_mv:
            prev_mv.exited_at = app_now()

        device.current_stage = to_stage
        device.updated_at    = app_now()
        db.add(StageMovement(device_id=device.id, from_stage=prev, to_stage=to_stage,
                             moved_by=current_user.username,
                             notes=f"Return approved ({ret.action_taken}): {ret.reason}"))

    ret.approval_status = 'approved'
    ret.approved_by     = current_user.username
    ret.approved_at     = app_now()

    await audit(db, user=current_user, action="RETURN_APPROVED",
                table_name="returns", record_id=str(ret.id),
                new_value={"approved_by": current_user.username,
                           "reentered_stage": ret.reentered_stage},
                request=request)
    await db.commit()
    return RedirectResponse(url="/returns/pending?success=Return+approved", status_code=302)


# ── Manager: reject return ────────────────────────────────────────────────────

@router.post("/returns/{return_id}/reject")
async def reject_return(
    request: Request,
    return_id: str,
    rejection_reason: str = Form(default=""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role not in MANAGER_ROLES:
        return RedirectResponse(url="/returns/pending?error=Access+denied", status_code=302)

    ret_result = await db.execute(select(Return).where(Return.id == return_id))
    ret = ret_result.scalar_one_or_none()
    if not ret:
        return RedirectResponse(url="/returns/pending?error=Return+not+found", status_code=302)
    if ret.approval_status != 'pending':
        return RedirectResponse(
            url=f"/returns/pending?error=Return+already+{ret.approval_status}", status_code=302
        )

    # Rejected (2026-11-09, Pankaj): the tag goes back to Sold and leaves the
    # Return Stock tab. Submitting the return had already moved it to Stock In;
    # if repair has started since (it left Stock In), rejecting is refused.
    device = (await db.execute(select(Device).where(Device.id == ret.device_id))).scalar_one_or_none()
    if device and device.current_stage not in (DeviceStage.stock_in, DeviceStage.sold):
        return RedirectResponse(
            url="/returns/pending?error=" + quote_plus(
                f"{device.barcode} is already at {device.current_stage.value.replace('_', ' ').title()} "
                "— repair has started, so the return can no longer be rejected."), status_code=302)
    if device:
        if device.current_stage != DeviceStage.sold:
            prev = device.current_stage
            prev_mv = (await db.execute(
                select(StageMovement)
                .where(StageMovement.device_id == device.id,
                       StageMovement.to_stage  == prev,
                       StageMovement.exited_at == None)  # noqa: E711
                .order_by(StageMovement.moved_at.desc())
            )).scalars().first()
            if prev_mv:
                prev_mv.exited_at = app_now()
            device.current_stage = DeviceStage.sold
            db.add(StageMovement(device_id=device.id, from_stage=prev, to_stage=DeviceStage.sold,
                                 moved_by=current_user.username,
                                 notes=f"Return rejected — back to Sold: {rejection_reason or 'no reason given'}"))
        device.return_status = False
        device.tag_return_status = "Return Rejected"
        device.updated_at = app_now()

    ret.approval_status  = 'rejected'
    ret.approved_by      = current_user.username
    ret.approved_at      = app_now()
    ret.rejection_reason = rejection_reason or None

    await audit(db, user=current_user, action="RETURN_REJECTED",
                table_name="returns", record_id=str(ret.id),
                new_value={"rejected_by": current_user.username,
                           "reason": rejection_reason},
                request=request)
    await db.commit()
    return RedirectResponse(url="/returns/pending?success=Return+rejected", status_code=302)


# ── Link Sales Person names to users (2026-11-12, Pankaj) ─────────────────────
# Old sales carry the Sales Person as typed text. Sales report → "Link Sales
# Person" lists each distinct name with its sale count and links it to a user;
# every sale with that name (same letters, ignoring case and spaces) gets the
# user's username in sales_person_username, which the TeleSales Dashboard uses.

def _sp_key(name: str) -> str:
    return " ".join((name or "").split()).lower()


@router.get("/sales/sales-person-links/data")
async def sales_person_links_data(db: AsyncSession = Depends(get_db),
                                  current_user: User = Depends(require_module_perm("sales_list", "edit"))):
    from utils.sales_person import sales_person_user_options
    rows = (await db.execute(
        select(Sale.sales_person, Sale.sales_person_username, func.count(Sale.id))
        .where(Sale.sales_person.isnot(None), func.trim(Sale.sales_person) != "")
        .group_by(Sale.sales_person, Sale.sales_person_username))).all()
    users = (await db.execute(select(User.username, User.full_name).where(User.status.isnot(False)))).all()   # suggest active users only
    by_name = {}
    for u, f in users:
        by_name.setdefault(_sp_key(f or ""), u)
        by_name.setdefault(_sp_key(u), u)
    names = {}
    for name, uname, n in rows:
        k = _sp_key(name)
        o = names.setdefault(k, {"name": " ".join(name.split()), "sales": 0, "linked": 0, "users": set()})
        o["sales"] += n
        if uname:
            o["linked"] += n
            o["users"].add(uname)
    out = []
    for k, o in names.items():
        current = sorted(o["users"])[0] if len(o["users"]) == 1 else ""
        out.append({"name": o["name"], "sales": o["sales"], "linked": o["linked"],
                    "username": current, "suggested": "" if current else by_name.get(k, "")})
    out.sort(key=lambda x: (x["linked"] >= x["sales"], -x["sales"], x["name"].lower()))
    return {"names": out, "users": await sales_person_user_options(db)}


@router.post("/sales/sales-person-links")
async def sales_person_links_save(request: Request, db: AsyncSession = Depends(get_db),
                                  current_user: User = Depends(require_module_perm("sales_list", "edit"))):
    from services.audit_engine import audit
    form = await request.form()
    names, unames = form.getlist("name"), form.getlist("username")
    valid = set((await db.execute(select(User.username))).scalars().all())
    changed, linked_names = 0, 0
    for name, uname in zip(names, unames):
        uname = (uname or "").strip()
        k = _sp_key(name)
        if not k or (uname and uname not in valid):
            continue
        res = await db.execute(
            update(Sale)
            .where(func.lower(func.regexp_replace(func.trim(Sale.sales_person), r"\s+", " ", "g")) == k,
                   or_(Sale.sales_person_username.is_(None), Sale.sales_person_username != (uname or None))
                   if uname else Sale.sales_person_username.isnot(None))
            .values(sales_person_username=uname or None)
            .execution_options(synchronize_session=False))
        if res.rowcount:
            changed += res.rowcount
            linked_names += 1
            await audit(db, action="SALES_PERSON_LINKED", user=current_user, table_name="sales",
                        record_id=f"name:{k}"[:50], old_value=None,
                        new_value={"sales_person": name, "username": uname or None, "sales": res.rowcount},
                        request=request)
    await db.commit()
    return JSONResponse({"ok": True, "names": linked_names, "sales": changed})


# ── …only the ticked sales (2026-12-23, Pankaj) ──────────────────────────────
# With sales ticked on /sales the same window lists just those sales, and Save
# changes the Sales Person on them alone (other sales with that name stay).
_SP_PICK_MAX = 500


def _sale_ids(raw) -> list:
    out = []
    for r in raw:
        try:
            out.append(_uuid.UUID(str(r).strip()))
        except ValueError:
            continue
    return list(dict.fromkeys(out))


@router.post("/sales/sales-person-links/selected")
async def sales_person_selected(sale_ids: str = Form(""), db: AsyncSession = Depends(get_db),
                                current_user: User = Depends(require_module_perm("sales_list", "edit"))):
    """The ticked sales with their current Sales Person (reads only; POST
    because the id list can be too long for a URL)."""
    from utils.sales_person import sales_person_user_options, sales_person_display, linked_name_map, is_internal_sale
    ids = _sale_ids((sale_ids or "").split(","))
    if len(ids) > _SP_PICK_MAX:
        return JSONResponse({"ok": False, "error": f"At most {_SP_PICK_MAX} sales at a time. {len(ids)} are ticked."})
    rows = (await db.execute(select(Sale, Device.barcode).outerjoin(Device, Sale.device_id == Device.id)
                             .where(Sale.id.in_(ids)).order_by(Sale.sold_at.desc(), Sale.sale_number))).all() if ids else []
    names = await linked_name_map(db)
    return JSONResponse({"ok": True, "users": await sales_person_user_options(db), "sales": [
        {"id": str(s.id), "number": s.sale_number or "", "invoice": s.invoice_no or "", "tag": tag or "",
         "now": sales_person_display(s, names), "username": s.sales_person_username or "",
         "internal": is_internal_sale(s)} for s, tag in rows]})


@router.post("/sales/sales-person-links/selected/save")
async def sales_person_selected_save(request: Request, db: AsyncSession = Depends(get_db),
                                     current_user: User = Depends(require_module_perm("sales_list", "edit"))):
    from services.audit_engine import audit
    form = await request.form()
    want = {}
    for sid, uname in zip(form.getlist("sale_id"), form.getlist("username")):
        for i in _sale_ids([sid]):
            want[i] = (uname or "").strip()
    if not want or len(want) > _SP_PICK_MAX:
        return JSONResponse({"ok": False, "error": "No sales to change"}, status_code=400)
    users = {u: (f or u).strip()[:100] for u, f in (await db.execute(
        select(User.username, User.full_name).where(User.username.in_([u for u in want.values() if u])))).all()}
    changed = 0
    for s in (await db.execute(select(Sale).where(Sale.id.in_(list(want))))).scalars().all():
        uname = want[s.id]
        if uname and uname not in users:
            continue
        old = {"sales_person": s.sales_person, "username": s.sales_person_username}
        if uname:
            s.sales_person, s.sales_person_username = users[uname], uname
        else:                                   # "Not linked": keeps the name, drops the user
            s.sales_person_username = None
        new = {"sales_person": s.sales_person, "username": s.sales_person_username}
        if new == old:
            continue
        changed += 1
        await audit(db, action="SALE_PERSON_CHANGED", user=current_user, table_name="sales", record_id=str(s.id),
                    old_value={"sale_number": s.sale_number, **old}, new_value={"sale_number": s.sale_number, **new},
                    request=request)
    await db.commit()
    return JSONResponse({"ok": True, "sales": changed})


# ── Edit a sold invoice in the Tag Sale form (2026-12-15, Pankaj) ────────────
# The Sales list's pencil opens the Tag Sale form with every tag on the sale's
# Invoice Number and their current prices, customer, sales person, payment,
# notes and adapters. Prices change per model or per tag just like a new sale;
# Save updates those sale records. The tags, Invoice Number, date, warranty
# and billing / dispatch stay as sold (those have their own tools).
async def _edit_group(db, sale_id):
    from routers.invoices import _invoice_group
    return await _invoice_group(db, sale_id)


@router.get("/sales/{sale_id}/edit-invoice", response_class=HTMLResponse)
async def sale_edit_invoice_form(request: Request, sale_id: str, db: AsyncSession = Depends(get_db),
                                 current_user: User = Depends(allowed),
                                 _perm: User = Depends(require_module_perm("sales_list", "edit"))):
    import json as _json
    from utils.price_export import price_add_block
    _blk = price_add_block(current_user, "sales", "/sales")
    if _blk is not None:
        return _blk
    group = await _edit_group(db, sale_id)
    if not group:
        return RedirectResponse(url="/sales?error=Sale+not+found", status_code=302)
    s0 = group[0]["sale"]
    tags = [g["device"].barcode for g in group]
    prices = {g["device"].barcode: float(g["sale"].sale_price or 0) for g in group}
    adp_qty = sum(int(g["sale"].adapter_qty or 0) for g in group)
    adp_total = sum(float(g["sale"].adapter_total or 0) for g in group)
    edit = {
        "sale_id": str(s0.id), "invoice_no": s0.invoice_no or "", "sale_numbers": [g["sale"].sale_number for g in group],
        "sold_at": s0.sold_at.strftime("%Y-%m-%d") if s0.sold_at else "",
        "fields": {"customer_name": s0.customer_name or "", "customer_phone": s0.customer_phone or "",
                   "customer_state": s0.customer_state or "", "customer_address": s0.customer_address or "",
                   "payment_mode": s0.payment_mode or "", "notes": s0.notes or "",
                   "sales_person": s0.sales_person or "", "sales_person_username": s0.sales_person_username or "",
                   "adapter_included": "yes" if adp_qty else "no", "adapter_qty": str(adp_qty or ""),
                   "adapter_total": (f"{adp_total:.2f}" if adp_qty else ""),
                   "adapter_unit_price": (f"{adp_total / adp_qty:.2f}" if adp_qty else "")},
        "prices": prices, "warranty": s0.warranty_type or "none",
    }
    resp = await _sale_new_response(request, None, ",".join(tags), len(tags), 0, db, current_user,
                                    template="sales/new_tag_sale.html", back="/sales")
    if hasattr(resp, "context"):
        resp.context["edit"] = edit
        resp.context["edit_json"] = _json.dumps(edit).replace("</", "<\\/")
        resp.context["error"] = None
        resp.body = resp.template.render(resp.context).encode()
        resp.headers["content-length"] = str(len(resp.body))
    return resp


@router.post("/sales/{sale_id}/edit-invoice")
async def sale_edit_invoice_save(request: Request, sale_id: str,
                                 sale_price: str = Form(""), price_groups: str = Form(""),
                                 customer_name: str = Form(""), customer_phone: str = Form(""),
                                 customer_state: str = Form(""), customer_address: str = Form(""),
                                 payment_mode: str = Form(""), notes: str = Form(""),
                                 sales_person: str = Form(""), sales_person_username: str = Form(""),
                                 adapter_included: str = Form("no"), adapter_qty: str = Form(""),
                                 adapter_unit_price: str = Form(""), adapter_total: str = Form(""),
                                 db: AsyncSession = Depends(get_db),
                                 current_user: User = Depends(allowed),
                                 _perm: User = Depends(require_module_perm("sales_list", "edit"))):
    import json as _json
    from decimal import Decimal, InvalidOperation
    from urllib.parse import quote
    from utils.price_export import price_add_block
    from utils.sales_person import resolve_sales_person
    _blk = price_add_block(current_user, "sales", "/sales")
    if _blk is not None:
        return _blk
    back = f"/sales/{sale_id}/edit-invoice"
    group = await _edit_group(db, sale_id)
    if not group:
        return RedirectResponse(url="/sales?error=Sale+not+found", status_code=302)

    def _dec(v):
        try:
            d = Decimal(str(v).replace(",", "").strip())
        except (InvalidOperation, ValueError):
            return None
        return d if d >= 0 else None

    # Prices worked out here from the form, never trusted as totals.
    by_tag = {}
    default = _dec(sale_price) if (sale_price or "").strip() else None
    if (price_groups or "").strip():
        try:
            for pg in _json.loads(price_groups):
                p = _dec(pg.get("price"))
                if p is None:
                    return RedirectResponse(url=back + "?error=" + quote("A price is not a number"), status_code=302)
                for b in str(pg.get("barcodes") or "").split(","):
                    if b.strip():
                        by_tag[b.strip()] = p
        except (ValueError, TypeError, AttributeError):
            return RedirectResponse(url=back + "?error=" + quote("Could not read the prices"), status_code=302)
    adp_qty, adp_unit, adp_total = await _adapter_values(adapter_included, adapter_qty, adapter_unit_price, adapter_total)
    if isinstance(adp_qty, str):
        return RedirectResponse(url=back + "?error=" + quote(adp_qty), status_code=302)
    sp_name, sp_username = await resolve_sales_person(db, sales_person_username, sales_person)

    changes = {}
    for i, g in enumerate(group):
        s, d = g["sale"], g["device"]
        new_price = by_tag.get(d.barcode, default)
        if new_price is None:
            return RedirectResponse(url=back + "?error=" + quote(f"Tag {d.barcode} has no price"), status_code=302)
        before = {"price": str(s.sale_price), "customer": s.customer_name, "sales_person": s.sales_person,
                  "payment": s.payment_mode, "adapter_qty": s.adapter_qty, "adapter_total": str(s.adapter_total or "")}
        s.sale_price = new_price
        s.customer_name = customer_name.strip() or None
        s.customer_phone = customer_phone.strip() or None
        s.customer_state = customer_state.strip() or None
        s.customer_address = customer_address.strip() or None
        s.payment_mode = payment_mode or s.payment_mode
        s.notes = notes.strip() or None
        s.sales_person, s.sales_person_username = sp_name, sp_username
        if i == 0:        # adapters live on the invoice's first tag
            s.adapter_qty, s.adapter_unit_price, s.adapter_total = (adp_qty, adp_unit, adp_total) if adp_qty else (0, None, None)
        else:
            s.adapter_qty, s.adapter_unit_price, s.adapter_total = 0, None, None
        after = {"price": str(s.sale_price), "customer": s.customer_name, "sales_person": s.sales_person,
                 "payment": s.payment_mode, "adapter_qty": s.adapter_qty, "adapter_total": str(s.adapter_total or "")}
        if before != after:
            changes[s.sale_number] = {"tag": d.barcode, "before": before, "after": after}
    s0 = group[0]["sale"]
    await audit(db, action="SALE_INVOICE_EDITED", user=current_user, table_name="sales",
                record_id=(s0.invoice_no or s0.sale_number)[:50],
                new_value={"invoice_no": s0.invoice_no, "tags": len(group), "changed": changes},
                notes="Edited in the Tag Sale form from the Sales list.", request=request)
    await db.commit()
    msg = f"Invoice {s0.invoice_no or s0.sale_number} updated: {len(changes)} of {len(group)} sale(s) changed"
    return RedirectResponse(url="/sales?success=" + quote(msg), status_code=302)
