"""Changed (verified) parts per device — the part-change lifecycle shown on
the Hardware Specification card and as a badge next to the Tag Number on the
pipeline pages.

A part counts as changed once its PartRequest reaches status "received"
(engineer verified it on the Device Profile, or Mark Complete auto-verified
it). Each change then has its own state, worked out from what happened
AFTER it — never from the tag's current stage, so a sold tag that comes back
keeps its history intact:

    pending  verified, no Final QC pass since          -> orange "Changed" badge
    passed   a Final QC pass happened after it          -> value in green
             (or a Pre-Sale IQC Mark Complete — tags already in Ready for
             Sale never reach Final QC again; 2026-10-29)
    sold     a sale happened after that pass            -> value in blue

On Final QC pass, pending RAM / Hard Drive changes are written onto the
device's own spec fields (apply_spec_changes_on_pass) so Ready for Sale, the
Model Summary, search and invoices show the real spec. The IQC inspection
record is never modified; the value the device had before is kept in the
DEVICE_SPEC_FROM_PARTS audit entry and shown in the tooltip.

SPEC_ROW maps a PARTS_MATRIX label (services/parts_required.py) to the row
label it belongs to in templates/devices/_iqc_full_report.html. Parts with
no matching row (covers, cables, External Battery, Master Data extras) still
appear in the card's "Updated Parts" list.
"""
from __future__ import annotations

import bisect
import json
import re
from datetime import datetime, timedelta
from html import escape

from sqlalchemy import select, or_, and_, not_
from sqlalchemy.ext.asyncio import AsyncSession

from models.part_request import PartRequest

SPEC_ROW = {
    # Hardware Specification rows
    "RAM": "RAM",
    "Hard Drive": "Hard Drive",
    "Keyboard": "Keyboard Working?",
    "Internal Battery": "Internal Battery",
    "Battery Cable": "Battery Cable",
    "Camera": "Web Cam",
    "DC Jack": "Charging Port",
    "LAN Port": "Ethernet Ports",
    "USB Port": "USB Ports Working?",
    "HDMI Port": "HDMI Port Working?",
    "Audio Jack": "Audio Jack Working?",
    "Speaker": "Speaker Status",
    "Fan": "Fan Working",               # label renamed 2026-12-15
    "Fan not working": "Fan Working",   # label 2026-12-10 .. 12-15
    "Fan Working": "Fan Working",       # older part requests
    "Motherboard": "Power Status",
    "Touchpad": "Touchpad Working?",
    "Click Button": "Click Function Working?",
    "Wi-Fi Card": "Wi-Fi",
    "DVD Drive": "DVD Drive",
    "HDD Connector": "HDD Connector",
    # Cosmetics section headers
    "Panel": "Display Panel",
    "Bezel": "Bezel Frame",
    "Screen": "Screen/Display",
    "Hinge": "Hinge",
    "Hinge Cover": "Hinge",
    "Bottom Base": "Bottom Base",
    "Touchpad Cover": "Palmrest",
}

# Rows whose new value is written onto the device at Final QC pass.
CAPACITY_PARTS = {"RAM", "Hard Drive"}

_STAGE_LABEL = {"l1": "L1/L2", "l2": "L1/L2", "l3": "L3/L4", "l4": "L3/L4"}
# Orange = changed, waiting for Final QC; green = QC passed; blue = sold.
# "orange" is not a Bootstrap 5 colour — ORANGE below is used inline for it.
STATE_COLOR = {"pending": "orange", "passed": "success", "sold": "primary"}
from services import system_colors as _sc   # noqa: E402
ORANGE = _sc.var("orange", "#fd7e14")   # follows System Colors (2026-12-13)
AUDIT_ACTION = "DEVICE_SPEC_FROM_PARTS"


# Part Master category -> parts-list label, for requests whose part_name is
# a Part Master name that isn't itself one of the fixed labels.
_CATEGORY_LABEL = {"ram": "RAM", "hdd": "Hard Drive", "ssd": "Hard Drive",
                   "hard drive": "Hard Drive", "nvme": "Hard Drive", "nvme ssd": "Hard Drive"}


def effective_label(r: PartRequest, sp=None) -> str:
    """The fixed parts-list label this request is for ("RAM", "Hard Drive",
    "Keyboard", …). part_name normally IS the label; otherwise the live Part
    Master name, then its category, decide. Falls back to part_name."""
    if r.part_name in SPEC_ROW or r.part_name in CAPACITY_PARTS:
        return r.part_name
    if sp is not None and sp.name in SPEC_ROW:
        return sp.name
    for cat in (r.part_category, sp.category if sp is not None else None):
        lab = _CATEGORY_LABEL.get((cat or "").strip().lower())
        if lab:
            return lab
    return r.part_name


def _details(r: PartRequest, sp=None) -> str:
    """What the part became, e.g. "256GB SSD". Shows the Part MODEL only —
    never the make alongside it. The model comes from the LIVE Part Master
    row (part_id) when it still exists, so renaming a part there updates
    every tag that used it; the request's own snapshot is the fallback for a
    part since deleted from Part Master."""
    model = (sp.model if sp is not None else None) or r.part_model
    bits = [r.part_capacity, r.part_type, model]
    out, seen = [], set()
    for b in bits:
        b = (b or "").strip()
        if b and b.lower() not in seen:
            seen.add(b.lower())
            out.append(b)
    return " ".join(out)


_TYPE_RE = re.compile(r"\b(nvme|ssd|hdd|emmc|ddr\d\w*|lpddr\d\w*)\b", re.I)


def capacity_and_type(r: PartRequest, sp=None):
    """(capacity_gb, type) for a RAM / Hard Drive change — the request's own
    capacity / type fields first, else read from the Part Master make/model
    text (e.g. "256GB SSD" -> (256, "SSD"))."""
    text = " ".join(t for t in [
        (sp.model if sp is not None else None) or r.part_model,
        (sp.make if sp is not None else None) or r.part_make,
        sp.name if sp is not None else None] if t)
    gb = parse_capacity_gb(r.part_capacity) or parse_capacity_gb(text, need_unit=True)
    ptype = (r.part_type or "").strip() or None
    if not ptype:
        m = _TYPE_RE.search(text)
        if m:
            t = m.group(1)
            ptype = "NVMe" if t.lower() == "nvme" else t.upper()
    return gb, ptype


async def spare_parts_for(db: AsyncSession, rows) -> dict:
    """{part_id: SparePart} for the live Part Master rows behind `rows`."""
    from models.spare_parts import SparePart
    ids = {r.part_id for r in rows if r.part_id}
    if not ids:
        return {}
    return {sp.id: sp for sp in (await db.execute(
        select(SparePart).where(SparePart.id.in_(ids)))).scalars().all()}


def _fmt(dt: datetime | None) -> str:
    return dt.strftime("%d %b %Y") if dt else "—"


def parse_capacity_gb(text: str | None, need_unit: bool = False) -> int | None:
    """'8GB' / '8 GB' / '1TB' -> GB as int; None when unreadable.

    The first number WITH a GB/TB unit wins, so "Laptop M.2 256GB" reads as
    256, not the 2 in "M.2". A bare number ("512") is accepted only when it
    is the whole value and need_unit is False."""
    if not text:
        return None
    t = str(text).lower()
    m = re.search(r"(\d+(?:\.\d+)?)\s*(tb|gb)\b", t)
    if m:
        n = float(m.group(1)) * (1024 if m.group(2) == "tb" else 1)
        return int(round(n)) if n > 0 else None
    if not need_unit:
        m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*", t)
        if m and float(m.group(1)) > 0:
            return int(round(float(m.group(1))))
    return None


def _first_after(times: list[datetime], t: datetime) -> datetime | None:
    i = bisect.bisect_right(times, t)
    return times[i] if i < len(times) else None


def classify(t: datetime | None, passes: list[datetime], sales: list[datetime]):
    """(state, pass_at, sold_at) for a change made at time t."""
    if t is None:
        return "pending", None, None
    p = _first_after(passes, t)
    if p is None:
        return "pending", None, None
    s = _first_after(sales, p)
    return ("sold" if s else "passed"), p, s


# Pre-Sale IQC Mark Complete times (2026-10-29) counted as "passes" are moved
# this much later, so a part auto-verified BY that Mark Complete (same
# timestamp) counts as passed by it — classify() wants a pass strictly after.
_PSIQC_EPS = timedelta(microseconds=1)


async def psiqc_completions(db: AsyncSession, ids) -> dict[str, list]:
    """Per device: completed Pre-Sale IQC WorkIDs' times (+ _PSIQC_EPS)."""
    from models.work_order import WorkOrder
    out: dict[str, list] = {}
    for did, at in (await db.execute(
        select(WorkOrder.device_id, WorkOrder.completed_at)
        .where(WorkOrder.device_id.in_(ids), WorkOrder.stage == "psiqc",
               WorkOrder.status == "completed", WorkOrder.completed_at.isnot(None))
    )).all():
        out.setdefault(str(did), []).append(at + _PSIQC_EPS)
    return out


async def _events(db: AsyncSession, ids):
    """Per device: sorted Final QC pass times (and Pre-Sale IQC Mark Complete
    times, 2026-10-29) and sale times."""
    from models.device import StageMovement, DeviceStage
    from models.sales import Sale

    passes: dict[str, list] = {}
    sales: dict[str, list] = {}
    from services.fqc_events import fqc_pass_movement
    from sqlalchemy import or_ as _or
    # Final QC pass = old Pass Hold move or new Final QC -> Ready pass (2026-12-03)
    for did, to_stage, at in (await db.execute(
        select(StageMovement.device_id, StageMovement.to_stage, StageMovement.moved_at)
        .where(StageMovement.device_id.in_(ids),
               _or(fqc_pass_movement(), StageMovement.to_stage == DeviceStage.sold))
    )).all():
        if at is None:
            continue
        bucket = sales if to_stage == DeviceStage.sold else passes
        bucket.setdefault(str(did), []).append(at)
    # Real sales only — External Tag / Credit Note returns create a ₹0
    # placeholder Sale that never actually sold the device.
    for did, at in (await db.execute(
        select(Sale.device_id, Sale.sold_at)
        .where(Sale.device_id.in_(ids), Sale.sold_at.isnot(None),
               or_(Sale.notes.is_(None),
                   and_(not_(Sale.notes.ilike("Placeholder sale — External%")),
                        not_(Sale.notes.ilike("%Credit Note%")))))
    )).all():
        sales.setdefault(str(did), []).append(at)
    for did, times in (await psiqc_completions(db, ids)).items():
        passes.setdefault(did, []).extend(times)
    for d in (passes, sales):
        for k in d:
            d[k].sort()
    return passes, sales


async def _applied(db: AsyncSession, ids) -> dict[str, dict]:
    """{part_request_id: {"old": text}} from DEVICE_SPEC_FROM_PARTS audits."""
    from models.engines import AuditLog
    out: dict[str, dict] = {}
    for (nv,) in (await db.execute(
        select(AuditLog.new_value)
        .where(AuditLog.action == AUDIT_ACTION, AuditLog.record_id.in_([str(i) for i in ids]))
    )).all():
        try:
            data = json.loads(nv or "{}")
        except ValueError:
            continue
        for a in data.get("applied", []):
            out[a.get("part_request_id")] = {"old": a.get("old") or "—"}
    return out


async def _manual_spec_edits(db: AsyncSession, device_id) -> dict:
    """{"RAM" / "Hard Drive": latest time it was saved from Edit Tag Details}
    (DEVICE_SPECS_QUICK_EDIT audits — routers/devices.py device_specs_quick_save)."""
    from models.engines import AuditLog
    out: dict = {}
    for ov, ts in (await db.execute(
            select(AuditLog.old_value, AuditLog.timestamp)
            .where(AuditLog.action == "DEVICE_SPECS_QUICK_EDIT", AuditLog.record_id == str(device_id)))).all():
        try:
            keys = json.loads(ov or "{}")
        except ValueError:
            continue
        for key, label in (("ram_gb", "RAM"), ("storage_gb", "Hard Drive")):
            if key in keys and ts and (label not in out or ts > out[label]):
                out[label] = ts
    return out


async def _received(db: AsyncSession, ids):
    return (await db.execute(
        select(PartRequest)
        .where(PartRequest.device_id.in_(ids), PartRequest.status == "received")
        .order_by(PartRequest.actioned_at.asc().nulls_last(), PartRequest.created_at.asc())
    )).scalars().all()


async def changed_parts_by_device(db: AsyncSession, device_ids) -> dict[str, dict]:
    """{device_id: {"items": [...], "by_key": {spec_row: {...}}}} — only devices
    with at least one changed part get an entry.

    by_key[row] = {"items": [...], "pending": [...], "done": latest non-pending
    item or None} — the card colours the value from "done" and adds the
    Changed badge when anything is still pending."""
    out: dict[str, dict] = {}
    ids = [i for i in device_ids if i]
    if not ids:
        return out
    rows = await _received(db, ids)
    if not rows:
        return out
    passes, sales = await _events(db, ids)
    ps_done = {did: set(t) for did, t in (await psiqc_completions(db, ids)).items()}
    applied = await _applied(db, ids)
    sps = await spare_parts_for(db, rows)
    for r in rows:
        did = str(r.device_id)
        sp = sps.get(r.part_id)
        label = effective_label(r, sp)
        when = r.actioned_at or r.created_at
        state, pass_at, sold_at = classify(when, passes.get(did, []), sales.get(did, []))
        rtype = (r.request_type or "new").lower()
        rtype_label = (f"Downgrade ({r.downgrade_type.title()})"
                       if rtype == "downgrade" and r.downgrade_type else rtype.title())
        ap = applied.get(str(r.id))
        if ap and state == "pending":
            # Already written onto the spec without a Final QC pass (verified
            # on a tag past Final QC, or the tag was moved past it) — done.
            state = "passed"
        item = {
            "id": str(r.id),
            "part_name": label,
            "details": _details(r, sp),
            "request_type": rtype_label,
            "stage": _STAGE_LABEL.get((r.stage or "").lower(), (r.stage or "").upper() or "—"),
            "qty": r.qty_handed_over or r.qty_requested or 1,
            "date": _fmt(when),
            "by": r.actioned_by or r.engineer_name or r.requested_by or "—",
            "spec_key": SPEC_ROW.get(label),
            "state": state,
            "color": STATE_COLOR[state],
            "pass_date": _fmt(pass_at),
            "sold_date": _fmt(sold_at),
            # Written onto the device's own RAM / Storage at Final QC pass
            "applied": bool(ap),
            "old_value": ap["old"] if ap else None,
        }
        by_psiqc = pass_at is not None and pass_at in ps_done.get(did, ())
        item["pass_kind"] = "Pre-Sale IQC" if by_psiqc else "Final QC"
        status = {"pending": "Pending Final QC",
                  "passed": (f"{item['pass_kind']} {'completed' if by_psiqc else 'passed'} {item['pass_date']}"
                             if pass_at else "Applied to spec"),
                  "sold": f"Sold {item['sold_date']}"}[state]
        item["status_label"] = status
        item["tooltip"] = (
            f"{item['part_name']} changed"
            + (f": {item['details']}" if item["details"] else "")
            + f" — {item['request_type']}, {item['stage']}, {item['date']}, by {item['by']}"
            + f" · {status}"
            + (f" · was {item['old_value']}" if item["old_value"] else "")
        )
        entry = out.setdefault(did, {"items": [], "by_key": {}})
        entry["items"].append(item)
        key = item["spec_key"]
        if key:
            slot = entry["by_key"].setdefault(key, {"items": [], "pending": [], "done": None})
            slot["items"].append(item)
            if state == "pending":
                slot["pending"].append(item)
            else:
                slot["done"] = item          # rows are in time order -> latest wins
    return out


# Brand icons (2026-11-29, scripts/brand_icons.py -> static/img/brand/):
#   pending -> chip_swap (part being swapped, not yet through Final QC)
#   passed  -> tick_refresh (green tick)
#   sold    -> tick_refresh with the colours swapped (blue tick)
_BADGE_IMG = {"pending": "parts-pending.svg", "passed": "parts-passed.svg", "sold": "parts-sold.svg"}


def _badge(state: str, title: str) -> str:
    # White disc behind the icon so it stays readable on a highlighted row
    # (e.g. the selected card on Final QC's blue list).
    return (f'<img src="/static/img/brand/{_BADGE_IMG[state]}" width="20" height="20" alt="Parts changed" '
            f'class="parts-badge ms-1 bg-white rounded-circle align-text-bottom" style="cursor:help;padding:1px" '
            f'title="{escape(title)}" aria-label="Parts changed">')


def _badges_from(data: dict) -> dict[str, str]:
    out = {}
    for did, entry in data.items():
        items = entry["items"]
        lines = []
        for it in items:
            lines.append(f"{it['part_name']}" + (f" → {it['details']}" if it["details"] else "")
                         + f" ({it['stage']}, {it['date']}) — {it['status_label']}")
        title = "Parts changed:\n" + "\n".join(lines)
        if any(it["state"] == "pending" for it in items):
            out[did] = _badge("pending", title)
        elif items[-1]["state"] == "sold":
            out[did] = _badge("sold", title)
        else:
            out[did] = _badge("passed", title)
    return out


async def parts_badge_map(db: AsyncSession, device_ids) -> dict[str, str]:
    """{device_id: badge HTML} for the Tag Number cell on pipeline pages.

    Pending change -> chip-swap icon; all QC-passed -> green-tick icon; the
    latest passed change already sold -> blue-tick icon. Hover lists every change."""
    from services.complaints import add_complaint_badges       # Complaint badge (2026-12-23)
    ids = list(device_ids or [])
    return await add_complaint_badges(db, _badges_from(await changed_parts_by_device(db, ids)), ids)


async def parts_display_map(db: AsyncSession, device_ids):
    """(badges, data) — the Tag Number badges plus the raw per-device change
    data, for tables that also colour their RAM / Storage cells with
    spec_cell(). One query set for both."""
    from services.complaints import add_complaint_badges
    ids = list(device_ids or [])
    data = await changed_parts_by_device(db, ids)
    return await add_complaint_badges(db, _badges_from(data), ids), data


def spec_cell(data: dict, device_id, key: str, text_html: str) -> str:
    """Colour a table's RAM ("RAM") or Storage ("Hard Drive") cell the same
    way the spec card does:
        pending  -> current value + orange "→ new part"
        passed   -> value in green  (already the new value, written at the pass)
        sold     -> value in blue
    A change that passed before values were written automatically (legacy,
    never applied) still shows only the new part, coloured; the stored value
    is in the tooltip.
    `text_html` must already be escaped."""
    entry = data.get(str(device_id)) if data else None
    slot = entry["by_key"].get(key) if entry else None
    if not slot:
        return text_html
    out = text_html
    d = slot["done"]
    if d:
        cls = "text-success" if d["color"] == "success" else "text-primary"
        tip = escape(d["tooltip"])
        if d["applied"]:
            out = f'<span class="fw-semibold {cls}" style="cursor:help" title="{tip}">{text_html}</span>'
        elif d["details"]:
            # Not written onto the device (passed before this was automatic):
            # still show ONLY the new value — the stored one goes in the tooltip.
            was = re.sub(r"<[^>]+>", "", text_html).strip()
            out = (f'<span class="fw-semibold {cls}" style="cursor:help" '
                   f'title="{tip} · stored value: {was}">{escape(d["details"])}</span>')
    if slot["pending"]:
        p = slot["pending"][-1]
        label = f"→ {escape(p['details'])}" if p["details"] else "Changed"
        out += (f' <span class="fw-semibold small text-nowrap" style="color:{ORANGE};cursor:help" '
                f'title="{escape(p["tooltip"])}"><i class="bi bi-arrow-repeat"></i> {label}</span>')
    return out


def _gb_text(gb: int | None) -> str:
    if not gb:
        return ""
    return f"{gb // 1024} TB" if gb >= 1024 and gb % 1024 == 0 else f"{gb} GB"


def _ram_text(device) -> str:
    return device.ram_summary or (f"{device.ram_gb} GB" if device.ram_gb else "—")


def _hdd_text(device) -> str:
    if device.hdd_summary:
        return device.hdd_summary
    bits = [_gb_text(device.storage_gb), device.storage_type or ""]
    return " ".join(b for b in bits if b) or "—"


def apply_part_to_device(device, r: PartRequest, sp=None):
    """Write one verified RAM / Hard Drive PartRequest onto the device.

    Replace / Downgrade set the value; New adds to what is there (a second
    stick or drive), or sets it when the device had none. Capacity and type
    come from the request, else the live Part Master row (`sp`). Returns
    (old_text, new_text), or None when it isn't RAM / Hard Drive or the
    capacity can't be read."""
    label = effective_label(r, sp)
    if label not in CAPACITY_PARTS:
        return None
    gb, ptype = capacity_and_type(r, sp)
    if not gb:
        return None
    rtype = (r.request_type or "new").lower()
    # Capacity + type only (e.g. "256GB SSD") — the part's make is not
    # written into the device's RAM / Hard Drive text.
    piece = " ".join(b for b in [_gb_text(gb), ptype] if b)
    if label == "RAM":
        old = _ram_text(device)
        if rtype == "new" and device.ram_gb:
            device.ram_gb = device.ram_gb + gb
            device.ram_summary = f"{device.ram_summary}, {piece}" if device.ram_summary else None
            try:
                device.total_ram_count = str(int(device.total_ram_count or 1) + 1)
            except ValueError:
                pass
        else:
            device.ram_gb = gb
            device.ram_summary = piece
            device.total_ram_count = "1"
        if ptype:
            device.ram_type = ptype
        device.total_ram_size = _gb_text(device.ram_gb)
        return old, _ram_text(device)
    old = _hdd_text(device)
    if rtype == "new" and device.storage_gb:
        device.hdd_capacity_gb = gb
        device.hdd_type = ptype
        device.hdd_summary = f"{device.hdd_summary}, {piece}" if device.hdd_summary else None
        try:
            device.total_hdd_count = str(int(device.total_hdd_count or 1) + 1)
        except ValueError:
            pass
        device.total_hdd_size = _gb_text((device.storage_gb or 0) + gb)
    else:
        device.storage_gb = gb
        if ptype:
            device.storage_type = ptype
        device.hdd_summary = piece
        device.total_hdd_count = "1"
        device.total_hdd_size = _gb_text(gb)
    return old, _hdd_text(device)


async def apply_spec_changes_on_pass(db: AsyncSession, device, user=None, request=None,
                                     notes: str = "Final QC pass — RAM/Hard Drive updated from verified part changes") -> list[dict]:
    """Write pending RAM / Hard Drive changes onto the device at Final QC pass.

    "Pending" = verified after the device's previous Final QC pass (or ever,
    if it never passed), so a rework loop never applies the same change
    twice. Must run BEFORE the pass StageMovement is added. Returns what
    changed."""
    from models.device import StageMovement, DeviceStage
    from services.audit_engine import audit

    q = select(PartRequest).where(
        PartRequest.device_id == device.id, PartRequest.status == "received")
    rows = (await db.execute(
        q.order_by(PartRequest.actioned_at.asc().nulls_last(), PartRequest.created_at.asc())
    )).scalars().all()
    if not rows:
        # No verified part changes = nothing to write (2026-12-01): skip the
        # audit-log look-ups below (~15 ms per tag; a 3,500-tag bulk move to
        # Ready to Sale spent ~50 s on them).
        return []
    from services.fqc_events import fqc_pass_movement
    last_pass = (await db.execute(
        select(StageMovement.moved_at)
        .where(StageMovement.device_id == device.id,
               fqc_pass_movement())   # old Pass Hold move or new Final QC -> Ready pass (2026-12-03)
        .order_by(StageMovement.moved_at.desc()).limit(1)
    )).scalar_one_or_none()
    sps = await spare_parts_for(db, rows)
    # Never write the same change twice (a "New" RAM/Hard Drive adds
    # capacity): changes already applied — at an earlier pass, on a move
    # past Final QC, or when verified on a tag already past it — are skipped.
    already = await _applied(db, [device.id])
    manual = await _manual_spec_edits(db, device.id)
    applied, kept = [], []
    for r in rows:
        if str(r.id) in already:
            continue
        when = r.actioned_at or r.created_at
        if last_pass is not None and when is not None and when <= last_pass:
            continue
        sp = sps.get(r.part_id)
        # Edit Tag Details wins (2026-10-30): once RAM / Hard Drive was saved
        # from the modal, a part requested BEFORE that save is already in the
        # typed value — applying it again at the pass would overwrite (or, for
        # a New part, add on top of) what the engineer saved.
        _m = manual.get(effective_label(r, sp))
        if _m is not None and r.created_at is not None and r.created_at <= _m:
            # Recorded as applied (value unchanged) so the RAM / Storage cells
            # show the saved value in green after the pass, not the part's.
            cur = _ram_text(device) if effective_label(r, sp) == "RAM" else _hdd_text(device)
            kept.append({"part_request_id": str(r.id), "part": effective_label(r, sp),
                         "request_type": (r.request_type or "new").lower(),
                         "old": cur, "new": cur, "kept_manual_edit": True})
            continue
        res = apply_part_to_device(device, r, sp)
        if not res:
            continue
        applied.append({"part_request_id": str(r.id), "part": effective_label(r, sp),
                        "request_type": (r.request_type or "new").lower(),
                        "old": res[0], "new": res[1]})
    if applied or kept:
        await audit(db, user=user, action=AUDIT_ACTION, table_name="devices",
                    record_id=str(device.id),
                    old_value={"barcode": device.barcode,
                               "values": {a["part"]: a["old"] for a in applied + kept}},
                    new_value={"barcode": device.barcode, "applied": applied + kept},
                    notes=notes,
                    request=request)
    return applied


# Stages a tag only reaches after Final QC has passed.
PAST_FINAL_QC = ("final_qc_pass_hold", "ready_to_sale")


def _stage_val(stage) -> str:
    return getattr(stage, "value", stage) or ""


async def apply_spec_changes_if_past_final_qc(db: AsyncSession, device, prev_stage, new_stage,
                                              user=None, request=None) -> list[dict]:
    """For generic stage moves (Bulk Customise "Move to Stage", manual Move,
    API move) that can take a tag into Final QC Pass Hold / Ready to Sale
    WITHOUT the Final QC Pass button — the only other place verified RAM /
    Hard Drive changes get written onto the device. Call BEFORE adding the
    move's StageMovement. No-op for any other move. (2026-10-15)"""
    if _stage_val(new_stage) not in PAST_FINAL_QC:
        return []
    if _stage_val(prev_stage) in PAST_FINAL_QC + ("sold",):
        return []          # already past Final QC — nothing was skipped
    return await apply_spec_changes_on_pass(
        db, device, user, request,
        notes=f"Moved to {_stage_val(new_stage)} without Final QC pass — RAM/Hard Drive updated from verified part changes")


async def apply_spec_changes_if_verified_late(db: AsyncSession, device, user=None,
                                              request=None) -> list[dict]:
    """A change verified while the tag is already past Final QC would never
    reach a Final QC pass, so it is written onto the spec right away.
    Call after the PartRequest is set to "received". (2026-10-15)"""
    if _stage_val(device.current_stage) not in PAST_FINAL_QC:
        return []
    return await apply_spec_changes_on_pass(
        db, device, user, request,
        notes="Part verified after Final QC — RAM/Hard Drive updated from verified part changes")
