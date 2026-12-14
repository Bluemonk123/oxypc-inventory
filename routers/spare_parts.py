"""
Spare Parts Router — double-entry ledger + negative stock guard + audit
"""
import asyncio
import csv
import io
import secrets
from templates_config import templates
from datetime import datetime
from utils.timezone import app_now
from fastapi import APIRouter, Depends, Form, File, UploadFile, Request, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse, JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func

from database import get_db
from utils.csv_decode import decode_csv_bytes
from models.user import User, UserRole
from models.device import Device
from models.lot import Lot
from models.spare_parts import SparePart, SparePartPurchase, SparePartConsumption, RAMTracking
from models.parts_grn import PartsGRN, PartsGRNLineItem
from utils.master_data import master_values
from models.repair import RepairJob, RepairStatus
from models.engines import SparePartsLedger
from models.part_sales import PartSaleRequest
from models.part_request import PartRequest, PartSourcingRequest
from models.part_estimate import PartEstimate
from auth.dependencies import get_current_user, require_roles, verify_csrf, require_module_perm
from services.audit_engine import audit

router = APIRouter(tags=["spare_parts"], dependencies=[Depends(verify_csrf)])
allowed = require_roles(UserRole.admin, UserRole.spare_parts_manager,
                         UserRole.qc_inspector, UserRole.sales_manager)

BULK_CSV_HEADERS = ["part_name", "category", "part_brand", "part_model", "crate_number",
                    "physical_qty", "price", "invoice_number", "po_number", "vendor_name",
                    "grn_number"]
BULK_CSV_EXAMPLE = ["DDR4 8GB RAM", "RAM", "Samsung", "M471A1K43", "CR-001", "10",
                    "500", "Internal", "Internal", "Internal", "Internal"]


def _new_bulk_part_id() -> str:
    return f"{secrets.randbelow(90_000_000) + 10_000_000:08d}"


async def _next_part_code(db: AsyncSession) -> str:
    result = await db.execute(select(func.count(SparePart.id)))
    count  = (result.scalar() or 0) + 1
    return f"PART-{count:04d}"


async def _computed_stock(part_id, db: AsyncSession) -> int:
    """Derive stock from ledger rather than stored column."""
    in_result  = await db.execute(
        select(func.sum(SparePartsLedger.qty))
        .where(SparePartsLedger.part_id == part_id, SparePartsLedger.entry_type == "IN")
    )
    out_result = await db.execute(
        select(func.sum(SparePartsLedger.qty))
        .where(SparePartsLedger.part_id == part_id, SparePartsLedger.entry_type == "OUT")
    )
    stock_in   = in_result.scalar() or 0
    stock_out  = out_result.scalar() or 0
    return stock_in - stock_out


async def _parts_consumption_rows(db, added_from="", added_to="", category="", part_name="", engineer="",
                                  device_windows=None):
    """Parts Consumption tab rows — one per (tag, part) "Part Changed"
    PartRequest roll-up, with the global filter bar applied. Shared by the
    page and its Repair Summary export (2026-10-29).
    device_windows = {device_id: (after, until)} keeps, for those tags, only
    parts verified after `after` and up to `until` (None = open) — the Final
    QC Pass export's "this refurbishment" window (2026-11-05)."""
    from datetime import date
    changed_rows = (await db.execute(
        select(PartRequest, Device.barcode, Lot.lot_number, Device.brand, Device.model)
        .join(Device, PartRequest.device_id == Device.id)
        .outerjoin(Lot, Device.lot_id == Lot.id)
        .where(PartRequest.status == "received")
    )).all()
    changed_part_ids = {r.part_id for r, _, _, _, _ in changed_rows if r.part_id}
    changed_sp_by_id = {}
    if changed_part_ids:
        changed_sp_by_id = {
            sp.id: sp for sp in (await db.execute(
                select(SparePart).where(SparePart.id.in_(changed_part_ids))
            )).scalars().all()
        }

    def _pc_in_date_range(actioned_at):
        if added_from:
            try:
                f = date.fromisoformat(added_from)
                if not actioned_at or actioned_at.date() < f:
                    return False
            except ValueError:
                pass
        if added_to:
            try:
                t = date.fromisoformat(added_to)
                if not actioned_at or actioned_at.date() > t:
                    return False
            except ValueError:
                pass
        return True

    tag_consumption = {}
    for r, barcode, lot_number, tag_make, tag_model in changed_rows:
        if not _pc_in_date_range(r.actioned_at):
            continue
        if device_windows is not None:
            win = device_windows.get(r.device_id)
            if win is None:
                continue
            after, until = win
            if after is not None and (r.actioned_at is None or r.actioned_at <= after):
                continue
            if until is not None and r.actioned_at is not None and r.actioned_at > until:
                continue
        sp = changed_sp_by_id.get(r.part_id)
        # Category / Part Name / Engineer apply here too (2026-10-19), so the
        # global filter bar covers every tab. Date stays the Verify date above.
        if category and ((sp.category if sp else r.part_category) or "").strip().lower() != category.strip().lower():
            continue
        if part_name and ((sp.name if sp else r.part_name) or "").strip().lower() != part_name.strip().lower():
            continue
        if engineer and (r.engineer_name or r.requested_by or "").strip().lower() != engineer.strip().lower():
            continue
        unit_price = float(sp.unit_price) if sp else 0.0
        # NOT `part_name` — that's this route's own Part Name FILTER query
        # param (see the function signature), and reusing the name here
        # silently clobbered it with whichever row happened to be last in
        # `changed_rows`, which is what the Part Name dropdown was echoing
        # back as "selected" regardless of what was actually picked (or on
        # a totally filter-less page load).
        consumed_part_name = (sp.name if sp else r.part_name) or "—"
        qty = r.qty_handed_over or 0
        key = (barcode, r.part_id or consumed_part_name)
        row = tag_consumption.setdefault(key, {
            "tag_number": barcode, "lot_number": lot_number, "device_id": r.device_id, "engineers": set(),
            "tag_make": tag_make or "—", "tag_model": tag_model or "—",
            "part_name": consumed_part_name,
            "unit_price": unit_price, "total_qty": 0, "total_price": 0.0, "date_added": None,
        })
        row["total_qty"] += qty
        if (r.engineer_name or r.requested_by or "").strip():
            row["engineers"].add((r.engineer_name or r.requested_by).strip())
        row["total_price"] += unit_price * qty
        if r.actioned_at and (row["date_added"] is None or r.actioned_at > row["date_added"]):
            row["date_added"] = r.actioned_at
    return sorted(tag_consumption.values(), key=lambda r: (r["tag_number"] or "", r["part_name"] or ""))


def _consumption_json(rows, user):
    """Parts Consumption tab rows as JSON (2026-12-09, page speed): DataTables
    draws only the visible page instead of parsing 2,000+ HTML rows."""
    import json
    from markupsafe import Markup
    from templates_config import templates as _t
    from utils.amounts import amt
    price = bool(_t.env.globals["can"](user, "spare_parts", "pricing"))
    out = [{
        "t": r["tag_number"] or "", "mk": r["tag_make"], "md": r["tag_model"], "l": r["lot_number"] or "",
        "d": r["date_added"].strftime("%d-%m-%Y") if r["date_added"] else "",
        "ds": r["date_added"].strftime("%Y%m%d%H%M%S") if r["date_added"] else "",
        "n": r["part_name"], "q": r["total_qty"],
        "u": ("\u20b9" + str(amt(r["unit_price"], 2))) if price else "\u2014",
        "p": ("\u20b9" + str(amt(r["total_price"], 2))) if price else "\u2014",
    } for r in rows]
    txt = json.dumps(out, separators=(",", ":"), ensure_ascii=False, default=str)
    return Markup(txt.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))


def _req_json(reqs, req_stock, faulty: bool = False):
    """JSON for a Part Requests / PSIQC / Faulty table (read by the page's JS).
    Same keys the template used to build row by row; "<" escaped so it is safe
    inside a <script type="application/json"> tag."""
    import json
    from markupsafe import Markup
    from templates_config import ist_date
    out = []
    for r in reqs:
        q = req_stock.get(str(r.id), {})
        st = q.get("s", 0)
        out.append({
            "id": str(r.id), "a": "Faulty" if faulty else (r.request_type or "new").capitalize(),
            "w": r.work_id or "", "t": r.request_type or "", "dg": r.downgrade_type or "", "b": r.barcode or "",
            "e": r.engineer_name or r.requested_by or "",
            "d": str(ist_date(r.created_at)) if r.created_at else "",
            "ds": r.created_at.strftime("%Y%m%d%H%M%S") if r.created_at else "",
            "n": r.part_name or "", "c": r.part_category or "", "cr": q.get("crate") or "",
            "mk": q.get("make") or "", "md": q.get("model") or "", "sn": q.get("new", 0), "sh": q.get("harvest", 0),
            "q": r.qty_requested, "h": r.qty_handed_over or 0, "s": st, "av": st > 0, "st": r.status or "",
        })
    txt = json.dumps(out, separators=(",", ":"), ensure_ascii=False, default=str)
    return Markup(txt.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))


@router.get("/spare-parts", response_class=HTMLResponse)
async def parts_list(request: Request, db: AsyncSession = Depends(get_db),
                     current_user: User = Depends(allowed),
                     added_from: str = "", added_to: str = "",
                     category: str = "", part_name: str = "", engineer: str = ""):
    from datetime import date

    # Part master — `all_parts` (unfiltered) feeds Qty Available cross-lookups
    # below (group_stock/part_stock/stock_by_name), which must see every part
    # regardless of the current filter — a Part Request for "Battery" still
    # needs a real answer even when the filter bar says Category=RAM. `parts`
    # is the filtered view the Part Master table and its tiles actually use.
    result = await db.execute(
        select(SparePart).where(SparePart.is_trashed == False)
        .order_by(SparePart.category, SparePart.name)
    )
    all_parts = result.scalars().all()

    def _in_filter(cat, name, created_at):
        if category and (cat or "").strip().lower() != category.strip().lower():
            return False
        if part_name and (name or "").strip().lower() != part_name.strip().lower():
            return False
        if added_from:
            try:
                f = date.fromisoformat(added_from)
                if not created_at or created_at.date() < f:
                    return False
            except ValueError:
                pass
        if added_to:
            try:
                t = date.fromisoformat(added_to)
                if not created_at or created_at.date() > t:
                    return False
            except ValueError:
                pass
        return True

    parts = [p for p in all_parts if _in_filter(p.category, p.name, p.created_at)]

    # Grouping key for "the same physical part" — name+make+model, so a
    # request for one laptop model's RAM doesn't get pooled in with an
    # unrelated model's RAM just because Part Master happens to label both
    # rows "RAM". Two blank make/model rows still match each other (neither
    # field is mandatory on Part Master), which is deliberate: an
    # undifferentiated part still pools with its own undifferentiated
    # duplicates, it just never crosses into a differentiated one.
    def _group_key(p):
        return ((p.name or "").strip().lower(),
                (p.make or "").strip().lower(),
                (p.model or "").strip().lower())

    # Stock (2026-10-31): one definition shared with the Dashboard and Device
    # Detail — services/parts_stock.live_map. Each Part Master row is one
    # crate's stock (Part Name + Make + Model + New/Harvest + Crate). Until
    # the Parts Data Fix is applied ("legacy" mode) live stock still nets
    # handovers by name+make+model group; afterwards it is the row's own count
    # (handover decrements the crate row) minus approved part-sale qty.
    from services.parts_stock import live_map as _live_map, sold_by_part as _sold_map, row_mode as _row_mode
    live_by_part = await _live_map(db, all_parts)
    sold_by_part = await _sold_map(db)
    stock_row_mode = await _row_mode(db)
    # Consumed column = handed over FROM this crate row (requests linked to it).
    consumed_by_part = {str(pid): int(n or 0) for pid, n in (await db.execute(
        select(PartRequest.part_id, func.sum(PartRequest.qty_handed_over))
        .where(PartRequest.part_id.isnot(None)).group_by(PartRequest.part_id))).all()}
    consumed_by_part.update(await _consumed_overrides(db))   # Edit Part → Consumed (2026-12-10)
    _ids = {str(p.id) for p in parts}
    total_consumed = sum(v for k, v in consumed_by_part.items() if k in _ids)

    def _live(p):
        return live_by_part.get(str(p.id), 0)

    # Part totals per name+make+model for the grouped Part Master view.
    group_totals: dict = {}
    for p in all_parts:
        g = group_totals.setdefault(_group_key(p), {"new": 0, "harvest": 0, "crates": set(), "rows": 0})
        g["harvest" if p.source == "harvest" else "new"] += _live(p)
        g["rows"] += 1
        g["crates"].add((p.crate_number or "").strip().lower())
    # Purchased Qty (2026-12-10, Pankaj): everything bought for this part name
    # (name + make + model) on Parts GRNs from the start — Physical Qty of each GRN
    # line (Invoice Qty when Physical was not entered). Harvested lines and trashed
    # GRNs are left out. Information only; In Stock is unchanged.
    # Each GRN line counts once: matched to its part by Part ID (the crate's part
    # code), else by the line's Part Name + Brand + Model (lines from bulk GRNs and
    # older GRNs often carry a Part ID no crate has).
    _codes = {p.part_code: _group_key(p) for p in all_parts if p.part_code}
    for g in group_totals.values():
        g["purchased"] = 0
    _norm = lambda v: (v or "").strip().lower()
    for code, pn, pb, pm, qty in (await db.execute(
            select(PartsGRNLineItem.part_id, PartsGRNLineItem.part_name, PartsGRNLineItem.part_brand,
                   PartsGRNLineItem.part_model,
                   func.coalesce(PartsGRNLineItem.physical_qty, PartsGRNLineItem.invoice_qty, 0))
            .join(PartsGRN, PartsGRNLineItem.grn_id == PartsGRN.id)
            .where(PartsGRN.is_trashed.isnot(True), PartsGRNLineItem.is_harvest.isnot(True)))).all():
        key = _codes.get(code) or (_norm(pn), _norm(pb), _norm(pm))
        if key in group_totals:
            group_totals[key]["purchased"] += int(qty or 0)
    # A part name with no GRN at all (added by hand or Upload New): Purchased =
    # what its New crates were added with = In Stock + Consumed + Sold
    # (2026-12-10, Pankaj). Harvest crates: added below.
    # Harvest crates (2026-12-10, Pankaj): counted too, with what they were added
    # with (In Stock + Consumed + Sold) — harvested parts never have a GRN — on top
    # of the GRN total / New-crate figure.
    _added: dict = {}
    _harv: dict = {}
    for p in all_parts:
        k, pid = _group_key(p), str(p.id)
        n = _live(p) + consumed_by_part.get(pid, 0) + int(sold_by_part.get(pid, 0) or 0)
        bucket = _harv if p.source == "harvest" else _added
        bucket[k] = bucket.get(k, 0) + n
    for k, g in group_totals.items():
        if not g["purchased"] and _added.get(k):
            g["purchased"] = _added[k]
        g["purchased"] += _harv.get(k, 0)
    part_group = {str(p.id): group_totals[_group_key(p)] for p in all_parts}

    # Summary stats
    total_part_types = len(parts)
    below_min_count  = sum(1 for p in parts if _live(p) <= p.min_stock_alert)
    out_of_stock_count = sum(1 for p in parts if _live(p) <= 0)
    total_stock_value = sum(float(p.unit_price or 0) * _live(p) for p in parts)

    total_qty = sum(_live(p) for p in parts)
    total_new = sum(1 for p in parts if (p.source or "new") != "harvest")
    total_harvest = sum(1 for p in parts if p.source == "harvest")

    # Tiles split New / Harvest (2026-11-04) over the same rows and the same
    # numbers as the Part Master table: Qty = In Stock, Types = rows, Low =
    # In Stock <= Min Alert (the red rows), Out = In Stock <= 0, Consumed /
    # Sold = those columns, Value = Unit Price x In Stock. The page recounts
    # them in the browser when the table's New / Harvest filter or search
    # narrows the rows, so tiles and table always agree.
    tile_stats = {k: {"qty": 0, "types": 0, "low": 0, "out": 0, "consumed": 0, "sold": 0, "value": 0.0}
                  for k in ("new", "harvest")}
    for p in parts:
        t = tile_stats["harvest" if p.source == "harvest" else "new"]
        lv = _live(p)
        t["qty"] += lv
        t["types"] += 1
        t["low"] += 1 if lv <= p.min_stock_alert else 0
        t["out"] += 1 if lv <= 0 else 0
        t["consumed"] += consumed_by_part.get(str(p.id), 0)
        t["sold"] += int(sold_by_part.get(str(p.id), 0) or 0)
        t["value"] += float(p.unit_price or 0) * lv

    # part_requested_count is computed further down, once part_reqs/faulty_reqs
    # (themselves filtered the same way as parts) are built — see below.
    part_sourced_count = (await db.execute(
        select(func.count(PartSourcingRequest.id)).where(PartSourcingRequest.status == "open")
    )).scalar() or 0

    # Last 100 purchases (with part name + code)
    purchases_result = await db.execute(
        select(SparePartPurchase, SparePart.name, SparePart.part_code)
        .join(SparePart, SparePartPurchase.part_id == SparePart.id)
        .order_by(SparePartPurchase.purchase_date.desc())
        .limit(100)
    )
    purchases = purchases_result.all()

    # Last 100 consumptions (with part name + code + device barcode)
    consumptions_result = await db.execute(
        select(SparePartConsumption, SparePart.name, SparePart.part_code, Device.barcode)
        .join(SparePart, SparePartConsumption.part_id == SparePart.id)
        .outerjoin(Device, SparePartConsumption.device_id == Device.id)
        .order_by(SparePartConsumption.used_at.desc())
        .limit(100)
    )
    consumptions = consumptions_result.all()

    # ── Parts Consumption tab (per tag number x part name): every PartRequest
    # row whose Action flipped to "Part Changed" (status == "received"), same
    # definition routers/devices.py uses for the per-device Parts Consumed
    # table on Device Detail — rolled up here by (device, part) so a tag that
    # had e.g. Keyboard changed once and RAM changed twice shows as two rows,
    # one per part name, each with its own quantity and price (2026-09-18;
    # previously rolled up by device alone into one row with device-wide
    # totals, which couldn't show which part cost what).
    #
    # "Date Added" (2026-09-18) = PartRequest.actioned_at, the moment the
    # engineer hit Verify on Device Detail's Parts Consumed table and status
    # flipped to "received" (see routers/part_requests.py::validate_receiving)
    # — the same global Added From/To filter now applies here too, against
    # that per-row timestamp (the MAX one contributing to a rolled-up row,
    # when several handovers of the same part landed on different dates).
    tag_consumption_rows = await _parts_consumption_rows(db, added_from, added_to, category, part_name, engineer)
    tag_consumption_tag_count = len({r["tag_number"] for r in tag_consumption_rows})

    # Parts consumed this month (count)
    today = date.today()
    consumed_this_month = sum(
        1 for c, *_ in consumptions
        if c.used_at and c.used_at.year == today.year and c.used_at.month == today.month
    )

    # ── Part requests raised by engineers (#11/#14) ──────────────────────────
    # "Faulty" button on Device Detail raises request_type='faulty' — those
    # land in their own Faulty Request tab instead of the normal Part Requests
    # tab (New/Replace requests only).
    all_part_reqs_unfiltered = (await db.execute(
        select(PartRequest).order_by(PartRequest.created_at.desc())
    )).scalars().all()
    # Every distinct engineer who has ever raised a request — sourced from
    # the fully unfiltered set so the dropdown's own option list never
    # shrinks just because another filter (category/date/engineer itself) is
    # already applied.
    engineer_options = sorted({
        (r.engineer_name or r.requested_by or "").strip()
        for r in all_part_reqs_unfiltered
        if (r.engineer_name or r.requested_by or "").strip()
    })
    # Filtered the same way as parts (category/part name/added-date), so the
    # global filter bar's stated scope — "Part Master, Part Requests and
    # Faulty Request" — actually holds for these two tables too.
    all_part_reqs = [
        r for r in all_part_reqs_unfiltered
        if _in_filter(r.part_category, r.part_name, r.created_at)
    ]
    # Engineer is its own filter, applied only here — Part Master rows have
    # no engineer to match against, so this deliberately isn't folded into
    # _in_filter (which parts/all_part_reqs share above). Without this,
    # "who does dilip_kumar actually still need parts for" was unanswerable
    # on this page: the tab showed every request ever raised, any engineer,
    # any status, any device, forever (see the 2026-09-14 investigation into
    # his 33-tag queue vs. 45 unrelated historical rows).
    if engineer:
        all_part_reqs = [
            r for r in all_part_reqs
            if (r.engineer_name or r.requested_by or "").strip().lower() == engineer.strip().lower()
        ]
    # Pre-Sale IQC requests (2026-10-30) get their own tab: raised from Device
    # Detail while a PSQC- WorkOrder is open, so create_part_request stamps
    # stage="psiqc" and the PSQC- work_id. Kept out of Part Requests so the
    # Parts Manager can tell pre-sale checks apart from repair-line requests.
    def _is_psiqc(r):
        return r.stage == "psiqc" or (r.work_id or "").startswith("PSQC-")
    psiqc_reqs = [r for r in all_part_reqs if r.request_type != "faulty" and _is_psiqc(r)]
    part_reqs = [r for r in all_part_reqs if r.request_type != "faulty" and not _is_psiqc(r)]
    faulty_reqs = [r for r in all_part_reqs if r.request_type == "faulty"]
    part_requested_count = sum(1 for r in all_part_reqs if r.status == "requested")

    # Qty Available on the Part Requests / Faulty Requests tables sums the New
    # and Harvest rows for the same physical part. Part Master keeps them as
    # separate rows (different `source`), but an engineer asking for a Keyboard
    # can be given either, so showing only the matched row's stock understated
    # what is actually on the shelf. Grouped on name+make+model so it stays a
    # like-for-like total rather than lumping every "Panel" together.
    #
    # Built from all_parts (not the filtered `parts`) — Qty Available has to
    # answer correctly for every request regardless of what the Category/Part
    # Name filter currently shows, or a filtered-out part's own request rows
    # would read as having zero stock. (_group_key defined earlier, above the
    # Consumed calculation, which needs the same name+make+model grouping.)
    group_stock: dict = {}
    for p in all_parts:
        group_stock[_group_key(p)] = group_stock.get(_group_key(p), 0) + _live(p)

    part_stock = {str(p.id): group_stock.get(_group_key(p), 0) for p in all_parts}

    # Qty Available is resolved by part NAME, not by the request's stored
    # part_id. 88% of live part_requests carry a part_id that is NULL or points
    # at a since-trashed Part Master row, so keying on the id showed 0 for
    # almost every request. Summing every active row with the same name also
    # gives the New + Harvest total the page is meant to show.
    stock_by_name: dict = {}
    for p in all_parts:
        k = (p.name or "").strip().lower()
        if k:
            stock_by_name[k] = stock_by_name.get(k, 0) + _live(p)
    part_meta = {
        str(p.id): {"crate": p.crate_number, "make": p.make, "model": p.model}
        for p in all_parts
    }

    # Qty Available per request (2026-11-02): the same match the Handover
    # modal uses — Part Name + the request's own Make / Model (name only when
    # the request has neither), summed over every crate, New + Harvest. The
    # old name-only total added up every make / model of e.g. "Internal
    # Battery"; Make / Model / Crate columns came from a stale part_id.
    def _n(v):
        return (v or "").strip().lower()
    rows_by_name: dict = {}
    for p in all_parts:
        if _n(p.name):
            rows_by_name.setdefault(_n(p.name), []).append(p)
    req_stock: dict = {}
    # Page speed (2026-12-05): many requests ask for the same Part Name +
    # Make + Model, and each one re-scanned every part of that name (about
    # 2 million checks per load). Work each combination out once.
    _stock_memo: dict = {}

    def _stock_for(name, make, model):
        key = (_n(name), _n(make), _n(model))
        if key not in _stock_memo:
            mine = rows_by_name.get(key[0], [])
            if key[1]:
                mine = [p for p in mine if _n(p.make) == key[1]]
            if key[2]:
                mine = [p for p in mine if _n(p.model) == key[2]]
            _stock_memo[key] = (sum(_live(p) for p in mine if p.source != "harvest"),
                                sum(_live(p) for p in mine if p.source == "harvest"),
                                sorted({p.crate_number for p in mine if p.crate_number and _live(p) > 0}))
        return _stock_memo[key]

    for r in all_part_reqs:
        new_q, hv_q, crates = _stock_for(r.part_name, r.part_make, r.part_model)
        meta = part_meta.get(str(r.part_id), {})
        req_stock[str(r.id)] = {
            "s": new_q + hv_q, "new": new_q, "harvest": hv_q,
            "crate": ", ".join(crates) or meta.get("crate") or "",
            "make": r.part_make or meta.get("make") or "",
            "model": r.part_model or meta.get("model") or "",
        }

    # ── Pending part-sourcing requests, mirrored read-only from CRM (#15) ────
    sourcing = (await db.execute(
        select(PartSourcingRequest).order_by(PartSourcingRequest.created_at.desc())
    )).scalars().all()
    # Global filter bar applies here too (2026-10-19): Added date = request
    # created, Part Name = the request's part, Category = its Part Master row.
    # Engineer has nothing to match on a sourcing request, so it is ignored.
    if category or part_name or added_from or added_to:
        _cat_by_part = {p.id: p.category for p in all_parts}
        sourcing = [s for s in sourcing
                    if _in_filter(_cat_by_part.get(s.part_id), s.part_name, s.created_at)]

    # ── Every estimate file from the same Generate click as each production
    # request — Part Estimate can write several files in one click (one per
    # Grade selected), all sharing the exact created_at stamp and lot_id, but
    # only ONE PartSourcingRequest is raised per click. Group by that shared
    # timestamp so the Part Name column can list every file from the batch
    # instead of the single one the request happens to be linked to.
    lot_ids = {s.lot_id for s in sourcing if s.source == "production" and s.lot_id}
    estimates_by_batch = {}
    if lot_ids:
        est_rows = (await db.execute(
            select(PartEstimate).where(
                PartEstimate.lot_id.in_(lot_ids), PartEstimate.file_name.isnot(None))
        )).scalars().all()
        by_lot_and_time = {}
        for e in est_rows:
            by_lot_and_time.setdefault((e.lot_id, e.created_at), []).append(e)
        for s in sourcing:
            if s.source == "production" and s.lot_id:
                estimates_by_batch[str(s.id)] = by_lot_and_time.get((s.lot_id, s.created_at), [])

    # map source_deal_id (UUID string) -> CRMSourcingDeal for download links + display
    from models.crm import CRMSourcingDeal
    deal_map = {}
    valid_ids = []
    for s in sourcing:
        if s.source_deal_id:
            try:
                valid_ids.append(str(__import__("uuid").UUID(s.source_deal_id)))
            except (ValueError, AttributeError, TypeError):
                continue
    if valid_ids:
        dm_r = await db.execute(select(CRMSourcingDeal).where(CRMSourcingDeal.id.in_(valid_ids)))
        for d in dm_r.scalars().all():
            deal_map[str(d.id)] = d
    # Deal documents = the deal page's Documents card (2026-11-11)
    from services.deal_documents import sourcing_deal_docs
    deal_docs = await sourcing_deal_docs(db, list(deal_map.values()))

    # ── GRN mapping for Part Master (#new): PartsGRNLineItem.part_id stores the
    # SparePart.part_code (see routers/parts_grn.py _new_part_id upsert). Map
    # each part_code to its most recent GRN line item + parent GRN number.
    part_codes = [p.part_code for p in parts if p.part_code]
    grn_by_part_code = {}
    if part_codes:
        li_rows = (await db.execute(
            select(PartsGRNLineItem, PartsGRN.grn_number)
            .join(PartsGRN, PartsGRNLineItem.grn_id == PartsGRN.id)
            .where(PartsGRNLineItem.part_id.in_(part_codes))
            .order_by(PartsGRN.date_received.desc().nullslast())
        )).all()
        for li, grn_number in li_rows:
            if li.part_id not in grn_by_part_code:
                grn_by_part_code[li.part_id] = {
                    "grn_id": str(li.grn_id), "grn_number": grn_number,
                    "is_harvest": li.is_harvest,
                }

    # Supplier Deal card (2026-11-12, Pankaj) — same card as Inventory Manager
    from services.supplier_deals import supplier_deal_context
    _sd = await supplier_deal_context(db, current_user, page="parts")
    from routers.part_estimation import production_part_qty   # Qty Requested = Total Part Quantity (2026-11-15)
    _prod_qty = await production_part_qty(db, sourcing)
    return templates.TemplateResponse("spare_parts/list.html", {
        "request": request, "parts": parts, "current_user": current_user,
        **_sd,
        "purchases": purchases, "consumptions": consumptions,
        "psiqc_reqs": psiqc_reqs,
        # Page speed (2026-12-09): the three request tables' JSON is built here
        # once with json.dumps instead of a Jinja loop per row (10k+ rows).
        "part_reqs_json": _req_json(part_reqs, req_stock),
        "psiqc_reqs_json": _req_json(psiqc_reqs, req_stock),
        "faulty_reqs_json": _req_json(faulty_reqs, req_stock, faulty=True),
        "consumption_json": _consumption_json(tag_consumption_rows, current_user),
        "stock_by_name": stock_by_name,
        "total_part_types": total_part_types,
        "total_qty": total_qty,
        "tile_stats": tile_stats,
        "total_new": total_new,
        "total_harvest": total_harvest,
        "below_min_count": below_min_count,
        "out_of_stock_count": out_of_stock_count,
        "part_requested_count": part_requested_count,
        "part_sourced_count": part_sourced_count,
        "total_stock_value": total_stock_value,
        "consumed_this_month": consumed_this_month,
        "total_consumed": total_consumed,
        "tag_consumption_rows": tag_consumption_rows,
        "tag_consumption_tag_count": tag_consumption_tag_count,
        "consumed_by_part": consumed_by_part,
        "sold_by_part": sold_by_part,
        "live_by_part": live_by_part, "part_group": part_group,
        "stock_row_mode": stock_row_mode,
        "part_reqs": part_reqs, "faulty_reqs": faulty_reqs, "part_stock": part_stock,
        "part_meta": part_meta, "req_stock": req_stock, "sourcing": sourcing, "prod_qty": _prod_qty,
        "deal_map": deal_map, "deal_docs": deal_docs, "estimates_by_batch": estimates_by_batch,
        "grn_docs": {},
        "grn_by_part_code": grn_by_part_code,
        "harvest_categories": await master_values(db, "iqc_part_category"),
        # Spare Part Names / Spare Part Brands for the Add Harvest Part modal.
        "part_names": await master_values(db, "part_category"),
        "part_brands": await master_values(db, "spare_part_brand"),
        # Echoed back into the global filter bar's own fields so they show
        # what's actually applied after the Filter button reloads the page.
        "added_from": added_from, "added_to": added_to,
        "filter_category": category, "filter_part_name": part_name,
        "filter_engineer": engineer, "engineer_options": engineer_options,
    })


async def build_repair_summary_xlsx(db, device_ids, parts_by_device, ready_pass=None,
                                   include_prices: bool = True, fqc_rows=None) -> bytes:
    """Repair Summary workbook (2026-10-29): one row per tag, in device_ids
    order — details, every changed part side by side (Part N Name / Part N
    Cost, as many pairs as the busiest tag needs), Total Parts Cost, Labour /
    Packing / Freight (Additional Rates, services/repair_cost.py), Grand
    Total. parts_by_device = {device_id: [Parts Consumption rows]} — a tag
    with no parts still gets its row. Used by Parts Manager (Parts
    Consumption tab) and WorkID Status. ready_pass = {device_id: (last pass
    datetime, times, moved-from label)} adds "Passed to Ready for Sale" /
    "Times Passed" / "Moved From" columns (WorkID Status, 2026-10-29).
    fqc_rows = {device_id: (last pass datetime, times, passed-to label,
    inspector)} — the Final QC Pass export (2026-11-05): "Final QC Pass Date"
    is then the pass inside the chosen dates (not the tag's latest ever) and
    "Times Passed" / "Passed To" / "Final QC By" follow it; sheet "Final QC Pass"."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter
    from models.device import STAGE_LABELS, StageMovement, DeviceStage
    from models.grn_import import GRNImport
    from services.pna_lookup import active_pna_parts
    from services.repair_cost import load_repair_rates, worked_l34_paint_ids, device_category
    from utils.device_spec import ram_text, storage_text
    from routers.devices import _build_location_map, _AGE_GROUPS, _ageing_cols, _working_days_fn
    from utils.timezone import app_now

    dev_ids = list(dict.fromkeys(d for d in device_ids if d))
    devices = {}
    for i in range(0, len(dev_ids), 5000):
        for d in (await db.execute(select(Device).where(Device.id.in_(dev_ids[i:i + 5000])))).scalars().all():
            devices[d.id] = d
    grn_nums = {d.grn_number for d in devices.values() if d.grn_number}
    grn_date = {}
    if grn_nums:
        for num, gd, ca in (await db.execute(
            select(GRNImport.grn_number, GRNImport.grn_date, GRNImport.created_at)
            .where(GRNImport.grn_number.in_(grn_nums)))).all():
            grn_date[num] = gd or (ca.date() if ca else None)
    fqc_pass = {}
    for i in range(0, len(dev_ids), 5000):
        for did, at in (await db.execute(
            select(StageMovement.device_id, func.max(StageMovement.moved_at))
            .where(StageMovement.device_id.in_(dev_ids[i:i + 5000]), StageMovement.from_stage == DeviceStage.final_qc,
                   StageMovement.to_stage.in_([DeviceStage.final_qc_pass_hold, DeviceStage.ready_to_sale]))
            .group_by(StageMovement.device_id))).all():
            fqc_pass[did] = at
    if fqc_rows is not None:
        fqc_pass = {did: v[0] for did, v in fqc_rows.items()}
    # In batches: one query can carry at most 32,767 values (WorkID Status
    # with no date range covers every tag).
    loc_map, pna = {}, {}
    for i in range(0, len(dev_ids), 10000):
        chunk = dev_ids[i:i + 10000]
        loc_map.update(await _build_location_map(db, chunk))
        pna.update(await active_pna_parts(db, set(chunk)))
    rates = await load_repair_rates(db)
    worked, l34, paint = await worked_l34_paint_ids(db, dev_ids)
    # Ageing columns (2026-12-02, Pankaj): the last 14 columns of the All
    # Inventory export — each stage's Date (latest visit) and Ageing (working
    # days), worked out by the same routers/devices._ageing_cols.
    moves_by: dict = {}
    for i in range(0, len(dev_ids), 10000):
        for did, to_stage, at in (await db.execute(
            select(StageMovement.device_id, StageMovement.to_stage, StageMovement.moved_at)
            .where(StageMovement.device_id.in_(dev_ids[i:i + 10000]))
            .order_by(StageMovement.moved_at.asc()))).all():
            moves_by.setdefault(did, []).append((to_stage, at))
    _today = app_now()
    _wdays = await _working_days_fn(db, _today)
    age_head = [c for name, _s in _AGE_GROUPS for c in (f"{name} (Date)", f"{name} (Ageing)")]

    n_parts = max((len(parts_by_device.get(d, ())) for d in dev_ids), default=0)
    head = ["Tag Number", "GRN", "Invoice Number", "Entity", "Device Type", "Grade", "Make", "Model", "CPU",
            "CPU Gen", "RAM", "Storage", "Screen Size", "Location ID", "Engineer Name", "Status", "PNA",
            "GRN Date", "Final QC Pass Date"]
    if ready_pass is not None:
        head += ["Passed to Ready for Sale", "Times Passed", "Moved From"]
    elif fqc_rows is not None:
        head += ["Times Passed", "Passed To", "Final QC By"]
    for i in range(1, n_parts + 1):
        head += [f"Part {i} Name", f"Part {i} Cost"]
    head += ["Total Parts Cost", "Labour Cost", "Packing Cost", "Freight Cost", "Grand Total"]
    head += age_head

    wb = Workbook()
    ws = wb.active
    ws.title = "Final QC Pass" if fqc_rows is not None else "Repair Summary"
    ws.append(head)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="0E3A7A")
        c.alignment = Alignment(vertical="center")

    for did in dev_ids:
        d = devices.get(did)
        if d is None:
            continue
        parts = parts_by_device.get(did, [])
        sid = str(did)
        bd = rates.breakdown(d, sid in worked, sid in l34, had_paint=sid in paint)
        parts_total = round(sum(float(p["total_price"]) for p in parts), 2)
        engineers = sorted({e for p in parts for e in p.get("engineers", ())})
        loc = (loc_map.get(sid) or {}).get("unit_id") or ""
        stage = STAGE_LABELS.get(d.current_stage, getattr(d.current_stage, "value", "") or "")
        line = [d.barcode, d.grn_number or "", d.invoice_number or "", d.entity or "",
                device_category(d), getattr(d.grade, "value", d.grade) or "", d.brand or "", d.model or "",
                d.cpu or "", d.generation or "", ram_text(d) or "", storage_text(d) or "",
                d.screen_size or "", loc, ", ".join(engineers), stage,
                "Yes" if pna.get(did) else "No",
                grn_date.get(d.grn_number), fqc_pass.get(did)]
        if ready_pass is not None:
            rp_at, rp_n, rp_from = ready_pass.get(did, (None, 0, ""))
            line += [rp_at, rp_n, rp_from]
        elif fqc_rows is not None:
            _at, fq_n, fq_to, fq_by = fqc_rows.get(did, (None, 0, "", ""))
            line += [fq_n, fq_to, fq_by]
        for p in parts:
            name = p["part_name"] + (f" x{p['total_qty']}" if (p.get("total_qty") or 0) > 1 else "")
            line += [name, round(float(p["total_price"]), 2)]
        line += ["", None] * (n_parts - len(parts))
        grand = parts_total + float(bd["labour"]) + float(bd["packing"]) + float(bd["freight"])
        line += [parts_total, float(bd["labour"]), float(bd["packing"]), float(bd["freight"]), round(grand, 2)]
        line += [v if v != "" else None for v in _ageing_cols(d, moves_by.get(did), _today, _wdays)]
        ws.append(line)

    # Pricing Export (2026-11-03): without it the cost columns are removed.
    if not include_prices:
        for idx in sorted((i + 1 for i, h in enumerate(head)
                           if h.endswith(" Cost") or h == "Grand Total"), reverse=True):
            ws.delete_cols(idx)
        head = [h for h in head if not (h.endswith(" Cost") or h == "Grand Total")]
    gd_col, fq_col = head.index("GRN Date") + 1, head.index("Final QC Pass Date") + 1
    for row in ws.iter_rows(min_row=2):
        row[gd_col - 1].number_format = "dd-mm-yyyy"
        row[fq_col - 1].number_format = "dd-mm-yyyy hh:mm"
        if ready_pass is not None:
            row[fq_col].number_format = "dd-mm-yyyy hh:mm"
        for c in row[len(head) - len(age_head):]:
            if c.column_letter and (head[c.column - 1].endswith("(Date)")):
                c.number_format = "dd-mm-yyyy"
    # same header colours as the All Inventory export: Date light maroon, Ageing dark maroon
    for c in ws[1][len(head) - len(age_head):]:
        bg, fg = ("E6B8B7", "632523") if head[c.column - 1].endswith("(Date)") else ("7B1F2B", "FFFFFF")
        c.fill = PatternFill("solid", fgColor=bg)
        c.font = Font(bold=True, color=fg)
    ws.freeze_panes = "B2"
    for i, col in enumerate(ws.iter_cols(min_row=1, max_row=min(ws.max_row, 300)), start=1):
        width = max((len(str(c.value)) for c in col if c.value is not None), default=8)
        ws.column_dimensions[get_column_letter(i)].width = min(max(width + 2, 10), 40)
    buf = io.BytesIO()
    await asyncio.to_thread(wb.save, buf)   # off the event loop (2026-12-14)
    return buf.getvalue()


def _xlsx_response(data: bytes, name: str):
    return StreamingResponse(io.BytesIO(data),
                             media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


async def _consumption_rows_from_form(db, form):
    """Parts Consumption rows for an export POST: the filter bar's fields, and
    (tags_given=1) only the tags the table's own search still shows."""
    rows = await _parts_consumption_rows(
        db, form.get("added_from", ""), form.get("added_to", ""), form.get("category", ""),
        form.get("part_name", ""), form.get("engineer", ""))
    if form.get("tags_given") == "1":
        only = {t.strip() for t in (form.get("tags") or "").split(",") if t.strip()}
        rows = [r for r in rows if r["tag_number"] in only]
    return rows


@router.post("/spare-parts/repair-summary")
async def parts_repair_summary_export(request: Request, db: AsyncSession = Depends(get_db),
                                      current_user: User = Depends(allowed)):
    """Parts Consumption tab -> "Repair Summary" (2026-10-29): the tags in the
    table (its filter bar and search), one row each — build_repair_summary_xlsx."""
    rows = await _consumption_rows_from_form(db, await request.form())
    by_tag: dict = {}
    for r in rows:
        by_tag.setdefault(r["device_id"], []).append(r)
    order = sorted(by_tag, key=lambda d: by_tag[d][0]["tag_number"] or "")
    from utils.price_export import can_export_prices
    data = await build_repair_summary_xlsx(db, order, by_tag,
                                           include_prices=can_export_prices(current_user, "spare_parts"))
    await audit(db, user=current_user, action="EXPORT_REPAIR_SUMMARY", table_name="part_requests",
                record_id=f"{len(order)} tags", new_value={"tags": len(order), "from": "parts_consumption"},
                request=request)
    await db.commit()
    return _xlsx_response(data, f"repair_summary_{app_now().strftime('%Y-%m-%d')}.xlsx")


@router.post("/spare-parts/consumption-summary")
async def parts_consumption_summary_export(request: Request, db: AsyncSession = Depends(get_db),
                                           current_user: User = Depends(allowed)):
    """Parts Consumption tab -> "Consumption Summary" (2026-10-29): the former
    Tags Summary + Parts Summary in one workbook — sheet "Tag Summary" (the
    table's rows) and sheet "Parts Summary" (one row per part name: count,
    unit price, total). Same rows as the table (filter bar + search). Prices
    only for roles with Parts Manager Pricing, as on the page."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    from models.role_permissions import has_perm
    rows = await _consumption_rows_from_form(db, await request.form())
    # Pricing Export (2026-11-03; was Pricing View) decides the price columns.
    pricing = has_perm(getattr(current_user.role, "value", current_user.role), "spare_parts", "pricing_export")

    wb = Workbook()

    def sheet(ws, head, lines):
        ws.append(head)
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="0E3A7A")
        for ln in lines:
            ws.append(ln)
        ws.freeze_panes = "A2"
        for i, col in enumerate(ws.iter_cols(min_row=1, max_row=min(ws.max_row, 300)), start=1):
            width = max((len(str(c.value)) for c in col if c.value is not None), default=8)
            ws.column_dimensions[get_column_letter(i)].width = min(max(width + 2, 10), 40)

    ws = wb.active
    ws.title = "Tag Summary"
    sheet(ws, ["Tag Number", "Tag Make", "Tag Model", "Lot Number", "Date Added", "Part Name Used",
               "Total Part Changed"] + (["Unit Price", "Total Price"] if pricing else []),
          [[r["tag_number"], r["tag_make"], r["tag_model"], r["lot_number"] or "",
            (r["date_added"].date() if hasattr(r["date_added"], "date") else r["date_added"]) if r["date_added"] else None,
            r["part_name"], r["total_qty"]]
           + ([round(r["unit_price"], 2), round(r["total_price"], 2)] if pricing else [])
           for r in rows])
    # Date Added as a real Excel date (2026-11-04) so Excel's date filter groups it by year / month.
    for (c,) in ws.iter_rows(min_row=2, min_col=5, max_col=5):
        c.number_format = "yyyy-mm-dd"
    by_part: dict = {}
    for r in rows:
        p = by_part.setdefault(r["part_name"], {"qty": 0, "total": 0.0, "unit": r["unit_price"], "tags": set()})
        p["qty"] += r["total_qty"] or 0
        p["total"] += r["total_price"] or 0
        p["tags"].add(r["tag_number"])
    sheet(wb.create_sheet("Parts Summary"),
          ["Part Name", "Part Count", "Tags"] + (["Unit Price", "Total Part Price"] if pricing else []),
          [[name, p["qty"], len(p["tags"])] + ([round(p["unit"], 2), round(p["total"], 2)] if pricing else [])
           for name, p in sorted(by_part.items(), key=lambda kv: (-kv[1]["qty"], kv[0]))])
    buf = io.BytesIO()
    await asyncio.to_thread(wb.save, buf)   # off the event loop (2026-12-14)
    await audit(db, user=current_user, action="EXPORT_CONSUMPTION_SUMMARY", table_name="part_requests",
                record_id=f"{len(rows)} rows", new_value={"rows": len(rows)}, request=request)
    await db.commit()
    return _xlsx_response(buf.getvalue(), f"consumption_summary_{app_now().strftime('%Y-%m-%d')}.xlsx")


@router.get("/spare-parts/new", response_class=HTMLResponse)
async def new_part_form(request: Request, db: AsyncSession = Depends(get_db),
                        current_user: User = Depends(allowed)):
    next_code = await _next_part_code(db)
    return templates.TemplateResponse("spare_parts/part_form.html", {
        "request": request, "next_code": next_code, "categories": await master_values(db, "iqc_part_category"),
        "current_user": current_user, "error": None,
    })


@router.post("/spare-parts/new")
async def create_part(
    request: Request,
    part_code: str = Form(...),
    name: str = Form(...),
    category: str = Form(...),
    unit_price: str = Form("0"),
    min_stock_alert: int = Form(0),
    supplier: str = Form(""),
    notes: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
    _perm: User = Depends(require_module_perm("spare_parts", "add")),
):
    # Pricing Add (2026-11-03): price 0 when the role may not set prices.
    from utils.price_export import can_add_prices as _cap
    if not _cap(current_user, "spare_parts"):
        unit_price = "0"
    part = SparePart(part_code=part_code, name=name, category=category,
                     unit_price=float(unit_price), min_stock_alert=min_stock_alert,
                     supplier=supplier or None, notes=notes or None, source='new')
    db.add(part)
    await db.commit()
    return RedirectResponse(url="/spare-parts?success=Part+added", status_code=302)


# Consumed overwrite (2026-12-10, Pankaj): Edit Part can set a crate's Consumed
# count. It is kept as an override in app_settings ("spc:<part id>") — no schema
# change — and shown instead of the handed-over total. Typing the real handed-
# over total again removes the override. In Stock is not changed by it.
_SPC = "spc:"


async def _consumed_overrides(db) -> dict:
    from models.settings import AppSetting
    rows = (await db.execute(select(AppSetting.key, AppSetting.value)
                             .where(AppSetting.key.like(_SPC + "%")))).all()
    out = {}
    for k, v in rows:
        try:
            out[k[len(_SPC):]] = max(0, int(v))
        except (TypeError, ValueError):
            pass
    return out


async def _consumed_real(db, part_id) -> int:
    return int((await db.execute(select(func.coalesce(func.sum(PartRequest.qty_handed_over), 0))
                                 .where(PartRequest.part_id == part_id))).scalar() or 0)


async def _consumed_shown(db, part) -> int:
    from models.settings import AppSetting
    ov = (await db.execute(select(AppSetting.value).where(AppSetting.key == _SPC + str(part.id)))).scalar_one_or_none()
    if ov is not None and str(ov).strip().isdigit():
        return int(ov)
    return await _consumed_real(db, part.id)


@router.get("/spare-parts/{part_id}/edit", response_class=HTMLResponse)
async def edit_part_form(part_id: str, request: Request,
                         db: AsyncSession = Depends(get_db),
                         current_user: User = Depends(allowed)):
    result = await db.execute(select(SparePart).where(SparePart.id == part_id))
    part = result.scalar_one_or_none()
    if not part:
        raise HTTPException(404, "Part not found")
    from services.parts_stock import live_map as _lm
    live_stock = (await _lm(db, [part])).get(str(part.id))
    # ?modal=1 (2026-11-05): just the form, for the Parts Manager Edit modal.
    modal = request.query_params.get("modal") == "1"
    return templates.TemplateResponse(
        "spare_parts/_edit_part_form.html" if modal else "spare_parts/edit_form.html", {
        "request": request, "part": part, "categories": await master_values(db, "iqc_part_category"),
        "live_stock": live_stock, "modal": modal,
        "consumed_shown": await _consumed_shown(db, part),
        # Spare Part Names / Spare Part Brands master dropdowns, wired to Part
        # Name and Part Make. part.name / part.make are injected as a fallback
        # option in the template when not present in these lists, so an older
        # row's value is never silently blanked by a select that doesn't
        # contain it.
        "part_names": await master_values(db, "part_category"),
        "part_brands": await master_values(db, "spare_part_brand"),
        "current_user": current_user, "error": None,
    })


@router.post("/spare-parts/{part_id}/edit")
async def update_part(
    part_id: str,
    name: str = Form(...),
    category: str = Form(...),
    unit_price: str = Form("0"),
    qty_in_stock: int = Form(None),
    min_stock_alert: int = Form(0),
    supplier: str = Form(""),
    notes: str = Form(""),
    part_lot: str = Form(""),
    crate_number: str = Form(""),
    make: str = Form(""),
    model: str = Form(""),
    shown_stock: str = Form(""),
    count_reason: str = Form(""),
    consumed_qty: str = Form(""),        # Consumed overwrite (2026-12-10)
    shown_consumed: str = Form(""),
    request: Request = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
):
    # Edit modal saves with fetch (2026-12-09, Pankaj): it gets JSON back and
    # updates the row in place, instead of reloading the whole (heavy) page.
    ajax = (request.headers.get("x-requested-with") or "").lower() == "fetch" if request else False

    def _fail(msg):
        if ajax:
            return JSONResponse({"ok": False, "error": msg}, status_code=400)
        from urllib.parse import quote_plus
        return RedirectResponse(url="/spare-parts?error=" + quote_plus(msg), status_code=302)

    result = await db.execute(select(SparePart).where(SparePart.id == part_id))
    part = result.scalar_one_or_none()
    if not part:
        if ajax:
            return JSONResponse({"ok": False, "error": "Part not found"}, status_code=404)
        raise HTTPException(404, "Part not found")
    # One row per Part Name + Make + Model + New/Harvest + Crate (2026-10-31):
    # an edit that would make this row a second copy of another is refused.
    from services.parts_stock import find_row as _find_crate_row
    _dup = await _find_crate_row(db, name, make.strip() or None, model.strip() or None,
                                 part.source, crate_number.strip() or None)
    from services.parts_stock import crate_conflict as _crate_conflict, conflict_text as _conflict_text
    _other = await _crate_conflict(db, name, make.strip() or None, model.strip() or None,
                                   crate_number.strip() or None, exclude_id=part.id)
    if _other is not None:
        return _fail("Not saved: " + _conflict_text(crate_number.strip(), _other))
    if _dup is not None and _dup.id != part.id:
        return _fail(f"Not saved: part {_dup.part_code} already holds {name} / {make or '-'} / {model or '-'} in crate "
                     f"{crate_number or '-'} — use Update Count on that row instead")
    from utils.price_export import price_unchanged as _pu   # Pricing Add (2026-11-03)
    if _pu(current_user, "spare_parts", unit_price):
        unit_price = str(part.unit_price or 0)
    part.name = name; part.category = category; part.unit_price = float(unit_price)
    part.min_stock_alert = min_stock_alert; part.supplier = supplier or None; part.notes = notes or None
    # Lot/make/model are optional and blank-means-clear, so an operator can
    # correct a wrong make by emptying the box rather than typing a placeholder.
    part.part_lot = part_lot.strip() or None
    part.crate_number = crate_number.strip() or None
    part.make = make.strip() or None
    part.model = model.strip() or None
    # Consumed overwrite (2026-12-10): only when the number was changed in the form.
    if consumed_qty.strip().isdigit() and consumed_qty.strip() != shown_consumed.strip():
        from models.settings import AppSetting
        new_c = int(consumed_qty.strip())
        real_c = await _consumed_real(db, part.id)
        key = _SPC + str(part.id)
        row = (await db.execute(select(AppSetting).where(AppSetting.key == key))).scalar_one_or_none()
        if new_c == real_c:
            if row is not None:
                await db.delete(row)
        elif row is None:
            db.add(AppSetting(key=key, value=str(new_c), description=f"Consumed overwrite {part.part_code}"[:200],
                              updated_by=current_user.username))
        else:
            row.value = str(new_c); row.updated_by = current_user.username
        # Balance follows (2026-12-10, Pankaj): consuming more takes the same number
        # off this crate's stock (less consumed puts it back), with a ledger line.
        try:
            old_c = int(shown_consumed.strip())
        except ValueError:
            old_c = new_c
        diff = new_c - old_c
        if diff:
            part.qty_in_stock = max(0, int(part.qty_in_stock or 0) - diff)
            db.add(SparePartsLedger(
                part_id=part.id, entry_type="OUT" if diff > 0 else "IN", qty=abs(diff),
                cost_per_unit=float(part.unit_price or 0), total_cost=abs(diff) * float(part.unit_price or 0),
                reference_type="adjustment", reference_id=None, created_by=current_user.username,
                notes=f"Edit Part consumed crate {part.crate_number or '-'}: {old_c} -> {new_c}",
            ))
        await audit(db, action="PART_CONSUMED_OVERWRITTEN", user=current_user, table_name="spare_parts",
                    record_id=str(part.id), old_value={"consumed": shown_consumed.strip(), "handed_over": real_c},
                    new_value={"consumed": new_c, "part_code": part.part_code, "crate": part.crate_number},
                    notes=(count_reason or "").strip()[:500] or None, request=request)
    # Balance box: applied only when its number was changed (2026-12-10) — after a
    # Consumed change it is set exactly to what was typed.
    if (qty_in_stock is not None and shown_stock.strip().lstrip("-").isdigit()
            and int(qty_in_stock) == int(shown_stock.strip())):
        pass
    elif qty_in_stock is not None and shown_stock.strip().lstrip("-").isdigit():
        # In Stock shown as the live count (2026-11-05, replaces Update Count):
        # In Stock becomes exactly the typed number — qty_in_stock moves by
        # the difference from the live figure, as Update Count did.
        from services.parts_stock import live_map as _lm
        shown = (await _lm(db, [part]))[str(part.id)]
        counted = max(0, int(qty_in_stock))
        delta = counted - shown
        if delta:
            part.qty_in_stock = int(part.qty_in_stock or 0) + delta
            db.add(SparePartsLedger(
                part_id=part.id, entry_type="IN" if delta > 0 else "OUT", qty=abs(delta),
                cost_per_unit=float(part.unit_price or 0), total_cost=abs(delta) * float(part.unit_price or 0),
                reference_type="adjustment", reference_id=None, created_by=current_user.username,
                notes=f"Edit Part count crate {part.crate_number or '-'}: {shown} -> {counted}",
            ))
            await audit(db, action="PART_COUNT_UPDATED", user=current_user, table_name="spare_parts",
                        record_id=str(part.id), old_value={"in_stock": shown},
                        new_value={"in_stock": counted, "crate": part.crate_number, "part_code": part.part_code},
                        notes=(count_reason or "").strip()[:500] or None, request=request)
    elif qty_in_stock is not None:
        new_qty = max(0, int(qty_in_stock))
        old_qty = int(part.qty_in_stock or 0)
        delta = new_qty - old_qty
        if delta != 0:
            # Write a compensating ledger entry so _computed_stock() (ledger-based,
            # used by the negative-stock guard in record_consumption) stays in sync
            # with qty_in_stock (column-based, used by Part Master + Part Request
            # display). Previously this edit path overwrote qty_in_stock directly
            # with no ledger entry, letting the two diverge over time.
            db.add(SparePartsLedger(
                part_id=part.id,
                entry_type="IN" if delta > 0 else "OUT",
                qty=abs(delta),
                cost_per_unit=float(part.unit_price),
                total_cost=abs(delta) * float(part.unit_price),
                reference_type="adjustment",
                reference_id=None,
                created_by=current_user.username,
                notes=f"Part Master manual stock adjustment: {old_qty} -> {new_qty}",
            ))
            await audit(db, action="PART_STOCK_ADJUSTED", user=current_user,
                        table_name="spare_parts_ledger", record_id=str(part.id),
                        notes=f"Adjust {old_qty} -> {new_qty} ({'+' if delta>0 else ''}{delta})")
        part.qty_in_stock = new_qty
    await db.commit()
    if ajax:
        from services.parts_stock import live_map as _lm
        from utils.amounts import amt as _amt
        live = (await _lm(db, [part]))[str(part.id)]
        price = float(part.unit_price or 0)
        return JSONResponse({"ok": True, "part": {
            "id": str(part.id), "code": part.part_code, "name": part.name or "", "category": part.category or "",
            "make": part.make or "", "model": part.model or "", "crate": part.crate_number or "",
            "min": int(part.min_stock_alert or 0), "live": int(live), "unit_price": price, "value": price * live,
            "price_txt": _amt(price, 2), "value_txt": _amt(price * live),
            "cons": await _consumed_shown(db, part),
        }})
    return RedirectResponse(url="/spare-parts?success=Part+updated", status_code=302)


@router.get("/spare-parts/crate-match")
async def crate_match(request: Request, name: str = "", make: str = "", model: str = "",
                      source: str = "new", crate: str = "",
                      db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Matched / Not-Matched for a Crate Number field (Parts GRN line, Add
    Harvest, Handover): is there a Part Master row for Part Name + Make +
    Model + Type + Crate, and how many are in it."""
    from services.parts_stock import match_info
    return JSONResponse(await match_info(db, name, make, model, source, crate))


@router.post("/spare-parts/{part_id}/update-count")
async def update_count(part_id: str, request: Request,
                       count: int = Form(...), reason: str = Form(""),
                       db: AsyncSession = Depends(get_db), current_user: User = Depends(allowed)):
    """Update Count (2026-10-31): the Parts Manager counted this crate; In
    Stock becomes exactly that number. Moves qty_in_stock by the difference
    between the counted and the shown (live) figure, so it is right in both
    stock modes. Logged old -> new with the reason."""
    from services.parts_stock import live_map
    part = (await db.execute(select(SparePart).where(
        SparePart.id == part_id, SparePart.is_trashed.isnot(True)))).scalar_one_or_none()
    if not part:
        return JSONResponse({"ok": False, "detail": "Part not found"}, status_code=404)
    if count < 0:
        return JSONResponse({"ok": False, "detail": "Count cannot be negative"}, status_code=400)
    shown = (await live_map(db, [part]))[str(part.id)]
    delta = int(count) - shown
    if delta:
        part.qty_in_stock = int(part.qty_in_stock or 0) + delta
        db.add(SparePartsLedger(
            part_id=part.id, entry_type="IN" if delta > 0 else "OUT", qty=abs(delta),
            cost_per_unit=float(part.unit_price or 0), total_cost=abs(delta) * float(part.unit_price or 0),
            reference_type="adjustment", reference_id=None, created_by=current_user.username,
            notes=f"Update Count crate {part.crate_number or '-'}: {shown} -> {count}",
        ))
    await audit(db, action="PART_COUNT_UPDATED", user=current_user, table_name="spare_parts",
                record_id=str(part.id), old_value={"in_stock": shown},
                new_value={"in_stock": int(count), "crate": part.crate_number, "part_code": part.part_code},
                notes=(reason or "").strip()[:500] or None, request=request)
    await db.commit()
    return JSONResponse({"ok": True, "old": shown, "new": int(count)})


@router.post("/spare-parts/{part_id}/set-type")
async def set_part_type(part_id: str, request: Request,
                        part_type: str = Form(""),
                        db: AsyncSession = Depends(get_db),
                        current_user: User = Depends(allowed)):
    """Inline Type select on Part Master (New/Replace/Upgrade/Downgrade). Called via
    fetch() from the table row, so it returns JSON rather than redirecting."""
    result = await db.execute(select(SparePart).where(SparePart.id == part_id))
    part = result.scalar_one_or_none()
    if not part:
        return JSONResponse({"ok": False, "error": "Part not found"}, status_code=404)
    valid = {"New", "Replace", "Upgrade", "Downgrade", ""}
    if part_type not in valid:
        return JSONResponse({"ok": False, "error": "Invalid type"}, status_code=400)
    part.part_type = part_type or None
    await audit(db, action="PART_TYPE_SET", user=current_user,
                table_name="spare_parts", record_id=str(part.id),
                notes=f"Type -> {part_type or '(cleared)'}")
    await db.commit()
    return JSONResponse({"ok": True})


@router.post("/spare-parts/{part_id}/delete")
async def delete_part(part_id: str, request: Request,
                      db: AsyncSession = Depends(get_db),
                      current_user: User = Depends(allowed)):
    result = await db.execute(select(SparePart).where(SparePart.id == part_id))
    part = result.scalar_one_or_none()
    if not part:
        raise HTTPException(404, "Part not found")
    part.is_trashed = True
    part.trashed_at = app_now()
    await audit(db, action="PART_MASTER_DELETE", user=current_user,
                table_name="spare_parts", record_id=str(part.id))
    await db.commit()
    return RedirectResponse(url="/spare-parts?success=Part+deleted", status_code=302)


@router.post("/spare-parts/bulk-delete")
async def bulk_delete_parts(request: Request, ids: list[str] = Form([]),
                            db: AsyncSession = Depends(get_db),
                            current_user: User = Depends(allowed)):
    deleted = 0
    for part_id in ids:
        result = await db.execute(select(SparePart).where(SparePart.id == part_id))
        part = result.scalar_one_or_none()
        if not part:
            continue
        part.is_trashed = True
        part.trashed_at = app_now()
        deleted += 1
    if deleted:
        await audit(db, action="PART_MASTER_BULK_DELETE", user=current_user,
                    table_name="spare_parts",
                    notes=f"Bulk soft-deleted {deleted} part(s): {', '.join(ids)}")
        await db.commit()
    return {"deleted": deleted}


@router.post("/spare-parts/bulk-edit")
async def bulk_edit_parts(request: Request, ids: list[str] = Form([]),
                          make: str = Form(""), category: str = Form(""), unit_price: str = Form(""),
                          db: AsyncSession = Depends(get_db),
                          current_user: User = Depends(allowed)):
    """Part Master Bulk Edit (2026-11-03): set Part Make, Part Category and/or
    Part Unit Price on the ticked rows. A blank field is left as it is. The
    price needs Pricing Add on Parts Manager. A row whose new Make would
    duplicate another row (same Name + Make + Model + New/Harvest + Crate) or
    clash with a different part in its crate is skipped and listed."""
    from models.role_permissions import has_perm as _hp
    from services.parts_stock import find_row as _find_crate_row, crate_conflict as _crate_conflict
    role = getattr(current_user.role, "value", current_user.role)
    make, category, unit_price = (make or "").strip(), (category or "").strip(), (unit_price or "").strip()
    if not (make or category or unit_price):
        return JSONResponse({"ok": False, "error": "Fill in at least one field."}, status_code=400)
    price = None
    if unit_price:
        if not _hp(role, "spare_parts", "pricing_add"):
            return JSONResponse({"ok": False, "error": "Your role cannot change prices (Pricing Add)."}, status_code=403)
        try:
            price = float(unit_price.replace(",", ""))
        except ValueError:
            return JSONResponse({"ok": False, "error": "Part Unit Price must be a number."}, status_code=400)
        if price < 0:
            return JSONResponse({"ok": False, "error": "Part Unit Price cannot be negative."}, status_code=400)
    parts = []
    for i in range(0, len(ids), 2000):
        parts += (await db.execute(select(SparePart).where(
            SparePart.id.in_(ids[i:i + 2000]), SparePart.is_trashed.isnot(True)))).scalars().all()
    updated, skipped, changes = 0, [], {}
    for part in parts:
        if make and make != (part.make or ""):
            dup = await _find_crate_row(db, part.name, make, part.model, part.source, part.crate_number)
            other = await _crate_conflict(db, part.name, make, part.model, part.crate_number, exclude_id=part.id)
            if (dup is not None and dup.id != part.id) or other is not None:
                skipped.append(f"{part.part_code} ({part.name}, crate {part.crate_number or '-'})")
                continue
        before = {"make": part.make, "category": part.category, "unit_price": float(part.unit_price or 0)}
        if make:
            part.make = make
        if category:
            part.category = category
        if price is not None:
            part.unit_price = price
        after = {"make": part.make, "category": part.category, "unit_price": float(part.unit_price or 0)}
        if after != before:
            changes[str(part.id)] = {"code": part.part_code, "before": before, "after": after}
            updated += 1
    if updated:
        await audit(db, action="PART_MASTER_BULK_EDIT", user=current_user, table_name="spare_parts",
                    record_id=f"bulk:{updated}",
                    new_value={"set": {k: v for k, v in (("make", make), ("category", category),
                                                         ("unit_price", price)) if v not in ("", None)},
                               "rows": changes if len(changes) <= 2000 else None},
                    notes="Reverse: put each row's 'before' values back.", request=request)
    await db.commit()
    return JSONResponse({"ok": True, "updated": updated, "skipped": skipped})


@router.get("/spare-parts/bulk-template")
async def download_bulk_template(current_user: User = Depends(get_current_user)):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(BULK_CSV_HEADERS)
    writer.writerow(BULK_CSV_EXAMPLE)
    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=part_master_bulk_template.csv"},
    )


@router.post("/spare-parts/bulk-upload")
async def bulk_upload_parts(
    request: Request,
    file: UploadFile = File(...),
    source: str = Form(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
):
    """Bulk-add Part Master rows from CSV via Download Sample / Upload New /
    Upload Harvest on the Parts Dashboard. Mirrors the manual Part GRN 'Add
    Item' flow: creates a PartsGRN header for the batch, a PartsGRNLineItem
    per row, and upserts the row into SparePart with the given source
    ('new' or 'harvest')."""
    # Pricing Add (2026-11-03): file prices ignored without it (the GRN price formula applies).
    from utils.price_export import can_add_prices as _cap
    _px_up = _cap(current_user, "spare_parts")
    if source not in ("new", "harvest"):
        raise HTTPException(400, "Invalid source")

    content = await file.read()
    text = decode_csv_bytes(content)

    reader = csv.DictReader(io.StringIO(text))
    rows = list(reader)
    if not rows:
        return RedirectResponse(url="/spare-parts?error=No+rows+found+in+file", status_code=302)

    grn_number = f"BULK-{secrets.randbelow(900_000) + 100_000}"
    grn = PartsGRN(
        grn_number=grn_number,
        po_number="Internal" if source == "harvest" else None,
        vendor_name="Internal" if source == "harvest" else None,
        invoice_number="Internal" if source == "harvest" else None,
        created_by=current_user.username,
    )
    db.add(grn)
    await db.flush()

    from services.parts_stock import find_row as _find_crate_row, live_map as _live_map
    from services.parts_stock import crate_conflict as _crate_conflict, conflict_text as _conflict_text
    from services.parts_stock import price_for as _price_for
    inserted, updated, errors = 0, 0, []
    for i, row in enumerate(rows, start=2):
        try:
            part_name = (row.get("part_name") or "").strip()
            if not part_name:
                errors.append(f"Row {i}: part_name is required")
                continue
            part_id = _new_bulk_part_id()
            qty = int((row.get("physical_qty") or "0").strip() or 0)
            price_raw = (row.get("price") or "").strip() if _px_up else ""   # Pricing Add (2026-11-03)
            price = float(price_raw) if price_raw else 0.0
            category = (row.get("category") or "Other").strip() or "Other"
            invoice_number = (row.get("invoice_number") or "Internal").strip() or "Internal"
            po_number = (row.get("po_number") or "Internal").strip() or "Internal"
            vendor_name = (row.get("vendor_name") or "Internal").strip() or "Internal"
            row_grn_number = (row.get("grn_number") or "Internal").strip() or "Internal"
            make = (row.get("part_brand") or "").strip() or None
            model = (row.get("part_model") or "").strip() or None
            crate_number = (row.get("crate_number") or "").strip() or None

            _li = PartsGRNLineItem(
                grn_id=grn.id,
                part_id=part_id,
                grn_number=row_grn_number,
                po_number=po_number,
                vendor_name=vendor_name,
                invoice_number=invoice_number,
                part_name=part_name,
                part_brand=make,
                part_model=model,
                invoice_qty=qty,
                physical_qty=qty,
                price=price,
                category=category,
                is_harvest=(source == "harvest"),
                crate_number=crate_number,
            )
            db.add(_li)

            # Crate rows (2026-10-31): a file row updates the Part Master row
            # for Part Name + Make + Model + New/Harvest + Crate, setting In
            # Stock to exactly the file's count; it never moves a part into
            # another crate (that used to make counts jump between crates).
            # No matching row -> a new crate row.
            _other = await _crate_conflict(db, part_name, make, model, crate_number)
            if _other is not None:
                errors.append(f"Row {i}: " + _conflict_text(crate_number, _other))
                db.expunge(_li)
                continue
            # Price (2026-11-02): a price in the file overwrites THIS row only
            # (like Edit Part). Blank price -> the formula: New = latest Parts
            # GRN price, Harvest = lowest Parts GRN price of the same Part Name
            # + Make + Model. Upload prices are not GRN prices: BULK- uploads
            # are left out of that formula (services/parts_stock).
            row_price, set_price = price, bool(price_raw)
            if not price_raw:
                _f_price = await _price_for(db, part_name, make, model, source)
                if _f_price is not None:
                    row_price, set_price = float(_f_price), True
            existing_part = await _find_crate_row(db, part_name, make, model, source, crate_number)
            if existing_part:
                _li.part_id = existing_part.part_code
                shown = (await _live_map(db, [existing_part]))[str(existing_part.id)]
                existing_part.qty_in_stock = int(existing_part.qty_in_stock or 0) + (qty - shown)
                if set_price:
                    existing_part.unit_price = row_price
                updated += 1
            else:
                db.add(SparePart(
                    part_code=part_id, name=part_name, category=category,
                    unit_price=row_price, qty_in_stock=qty, min_stock_alert=0,
                    supplier=vendor_name, source=source,
                    make=make, model=model, crate_number=crate_number,
                ))
                await db.flush()
            inserted += 1
        except Exception as e:
            errors.append(f"Row {i}: {str(e)}")

    await audit(db, action="PART_MASTER_BULK_UPLOAD", user=current_user,
                table_name="spare_parts", record_id=str(grn.id),
                new_value={"source": source, "inserted": inserted, "updated_crate_rows": updated,
                           "errors": len(errors)})
    await db.commit()
    return templates.TemplateResponse("bulk_upload/result.html", {
        "request": request, "current_user": current_user,
        "upload_type": f"Part Master ({'Harvest' if source == 'harvest' else 'New'})",
        "inserted": inserted, "errors": errors,
        "back_url": "/spare-parts",
    })


@router.get("/spare-parts/purchase", response_class=HTMLResponse)
async def purchase_log(request: Request, db: AsyncSession = Depends(get_db),
                       current_user: User = Depends(allowed)):
    result = await db.execute(
        select(SparePartPurchase, SparePart.name, SparePart.part_code)
        .join(SparePart, SparePartPurchase.part_id == SparePart.id)
        .order_by(SparePartPurchase.purchase_date.desc())
    )
    purchases   = result.all()
    parts_result= await db.execute(select(SparePart).order_by(SparePart.name))
    parts       = parts_result.scalars().all()
    return templates.TemplateResponse("spare_parts/purchase.html", {
        "request": request, "purchases": purchases, "parts": parts, "current_user": current_user,
    })


@router.post("/spare-parts/purchase")
async def record_purchase(
    request: Request,
    part_id: str = Form(...),
    qty: int = Form(...),
    unit_price: str = Form(...),
    supplier: str = Form(""),
    invoice_no: str = Form(""),
    purchase_date: str = Form(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
):
    total = float(unit_price) * qty
    purchase = SparePartPurchase(
        part_id=part_id, qty=qty, unit_price=float(unit_price), total_price=total,
        supplier=supplier or None, invoice_no=invoice_no or None,
        purchase_date=datetime.strptime(purchase_date, "%Y-%m-%d"),
        purchased_by=current_user.username,
    )
    db.add(purchase)

    # ── Ledger entry: IN ──────────────────────────────────────────────────
    db.add(SparePartsLedger(
        part_id=part_id, entry_type="IN", qty=qty,
        cost_per_unit=float(unit_price), total_cost=total,
        reference_type="purchase", reference_id=None,
        created_by=current_user.username,
    ))

    # Keep qty_in_stock in sync (for read performance)
    result = await db.execute(select(SparePart).where(SparePart.id == part_id))
    part = result.scalar_one_or_none()
    if part:
        part.qty_in_stock += qty
        part.unit_price   = float(unit_price)

    log = await audit(db, action="PARTS_PURCHASED", user=current_user,
                      table_name="spare_parts_ledger",
                      notes=f"IN {qty}x part {part_id} @ {unit_price}")
    db.add(log)

    await db.commit()
    return RedirectResponse(url="/spare-parts/purchase?success=Purchase+recorded", status_code=302)


@router.get("/spare-parts/consume", response_class=HTMLResponse)
async def consume_log(request: Request, db: AsyncSession = Depends(get_db),
                      current_user: User = Depends(get_current_user)):
    result = await db.execute(
        select(SparePartConsumption, SparePart.name, Device.barcode)
        .join(SparePart, SparePartConsumption.part_id == SparePart.id)
        .outerjoin(Device, SparePartConsumption.device_id == Device.id)
        .order_by(SparePartConsumption.used_at.desc())
    )
    consumptions = result.all()
    parts_result = await db.execute(
        select(SparePart).where(SparePart.qty_in_stock > 0).order_by(SparePart.name)
    )
    parts      = parts_result.scalars().all()
    lots_result= await db.execute(select(Lot).order_by(Lot.lot_number))
    lots       = lots_result.scalars().all()
    return templates.TemplateResponse("spare_parts/consume.html", {
        "request": request, "consumptions": consumptions, "parts": parts,
        "lots": lots, "current_user": current_user,
    })


@router.post("/spare-parts/consume")
async def record_consumption(
    request: Request,
    part_id: str = Form(...),
    qty_used: int = Form(...),
    device_barcode: str = Form(""),
    lot_id: str = Form(""),
    stage: str = Form(""),
    notes: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    part_result = await db.execute(select(SparePart).where(SparePart.id == part_id))
    part = part_result.scalar_one_or_none()
    if not part:
        raise HTTPException(404, "Part not found")

    # ── Negative stock guard (BR-05 / BR-16) ─────────────────────────────
    current_stock = await _computed_stock(part_id, db)
    if current_stock < qty_used:
        raise HTTPException(
            409,
            f"INVENTORY ENGINE: Insufficient stock — available {current_stock}, "
            f"requested {qty_used}. Consumption blocked."
        )

    device_id = None
    repair_job_id = None
    if device_barcode:
        dev_result = await db.execute(select(Device).where(Device.barcode == device_barcode))
        dev = dev_result.scalar_one_or_none()
        if dev:
            device_id = dev.id
            # Auto-link to the open repair job for this device (if any)
            job_result = await db.execute(
                select(RepairJob)
                .where(
                    RepairJob.device_id == dev.id,
                    RepairJob.status == RepairStatus.in_progress,
                )
                .order_by(RepairJob.started_at.desc())
                .limit(1)
            )
            open_job = job_result.scalars().first()
            if open_job:
                repair_job_id = open_job.id

    total = float(part.unit_price) * qty_used
    consumption = SparePartConsumption(
        part_id=part_id, qty_used=qty_used,
        unit_cost=float(part.unit_price), total_cost=total,
        device_id=device_id,
        repair_job_id=repair_job_id,
        lot_id=lot_id or None, stage=stage or None,
        used_by=current_user.username, notes=notes or None,
    )
    db.add(consumption)

    # ── Ledger entry: OUT ─────────────────────────────────────────────────
    db.add(SparePartsLedger(
        part_id=part_id, entry_type="OUT", qty=qty_used,
        cost_per_unit=float(part.unit_price), total_cost=total,
        reference_type="device_repair",
        reference_id=str(device_id) if device_id else None,
        device_id=device_id,
        created_by=current_user.username,
        notes=notes or None,
    ))

    # Keep qty_in_stock in sync
    part.qty_in_stock = max(0, part.qty_in_stock - qty_used)

    # ── Update device_costing if device is known ──────────────────────────
    if device_id:
        from services.cost_engine import refresh_parts_cost
        dev_r = await db.execute(select(Device).where(Device.id == device_id))
        dev   = dev_r.scalar_one_or_none()
        if dev:
            await refresh_parts_cost(dev, db)

    log = await audit(db, action="PARTS_CONSUMED", user=current_user,
                      table_name="spare_parts_ledger",
                      notes=f"OUT {qty_used}x {part.name} for device {device_barcode or 'N/A'}")
    db.add(log)

    await db.commit()
    return RedirectResponse(url="/spare-parts/consume?success=Consumption+recorded", status_code=302)


@router.get("/ram-tracking", response_class=HTMLResponse)
async def ram_list(request: Request, db: AsyncSession = Depends(get_db),
                   current_user: User = Depends(allowed)):
    result = await db.execute(
        select(RAMTracking, Device.barcode)
        .outerjoin(Device, RAMTracking.device_id == Device.id)
        .order_by(RAMTracking.at.desc())
    )
    entries = result.all()
    devices_result = await db.execute(select(Device).order_by(Device.barcode))
    devices = devices_result.scalars().all()
    return templates.TemplateResponse("spare_parts/ram.html", {
        "request": request, "entries": entries, "devices": devices, "current_user": current_user,
    })


@router.post("/ram-tracking")
async def record_ram(
    action: str = Form(...),
    device_barcode: str = Form(""),
    destination_barcode: str = Form(""),
    ram_gb: int = Form(...),
    ram_type: str = Form(""),
    notes: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(allowed),
):
    device_id = None; dest_id = None
    if device_barcode:
        r = await db.execute(select(Device).where(Device.barcode == device_barcode))
        d = r.scalar_one_or_none()
        if d:
            device_id = d.id
            if action == "removed":
                d.ram_gb = max(0, (d.ram_gb or 0) - ram_gb)
    if destination_barcode:
        r = await db.execute(select(Device).where(Device.barcode == destination_barcode))
        d = r.scalar_one_or_none()
        if d:
            dest_id = d.id
            if action in ("added", "cannibalized"):
                d.ram_gb = (d.ram_gb or 0) + ram_gb
    db.add(RAMTracking(action=action, device_id=device_id, destination_device_id=dest_id,
                       ram_gb=ram_gb, ram_type=ram_type or None,
                       by_user=current_user.username, notes=notes or None))
    await db.commit()
    return RedirectResponse(url="/ram-tracking?success=RAM+logged", status_code=302)


@router.post("/spare-parts/{part_id}/procure")
async def procure_from_master(part_id: str, request: Request,
                              db: AsyncSession = Depends(get_db),
                              current_user: User = Depends(allowed)):
    import uuid as _uuid
    try:
        uid = _uuid.UUID(part_id)
    except ValueError:
        raise HTTPException(404, "Part not found")
    part = (await db.execute(select(SparePart).where(SparePart.id == uid))).scalar_one_or_none()
    if not part:
        raise HTTPException(404, "Part not found")
    db.add(PartSourcingRequest(
        part_id=part.id,
        part_code=part.part_code,
        part_name=part.name,
        qty_requested=1,
        raised_by=current_user.username,
        status="open",
    ))
    await audit(db, action="PART_MASTER_PROCURE", user=current_user,
                table_name="part_sourcing_requests", record_id=str(part.id))
    await db.commit()
    return RedirectResponse(url="/spare-parts?success=Sent+to+sourcing", status_code=302)
