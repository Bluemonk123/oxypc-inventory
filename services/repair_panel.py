"""Side panel on L1/L2, L3/L4 and RMA Devices (2026-12-01, Pankaj).

Clicking a row opens a panel with the tag's Hardware Specification, PNA
Details, Parts Requested, Failed Reasons (L1/L2, L3/L4) or Return Reason /
Return Notes (RMA). Only entries of the tag's CURRENT cycle are shown: a tag
that was sold and came back starts a new cycle at its last sale; a tag never
sold has one cycle (everything).
"""
from sqlalchemy import func, select

from models.device import Device, DeviceStage, StageMovement, STAGE_LABELS
from models.part_request import PartRequest
from models.pna_part import DevicePNAPart

# Stages a "fail" move can come from (a fail note on these is a Failed Reason).
_FAIL_FROM = {"qc_check", "final_qc", "cosmetic_received", "cleaning", "putty", "dry_sanding",
              "masking", "painting", "water_sanding", "cosmetic_completed", "pre_sale_iqc"}

REQ_STATUS = {"requested": "Requested", "handed_over": "Handed over", "received": "Verified",
              "not_in_stock": "Not in stock", "procure": "Sent for sourcing", "scrapped": "Scrapped"}


def _fmt(dt, with_time=True):
    if not dt:
        return ""
    return dt.strftime("%d %b %Y %H:%M" if with_time else "%d %b %Y")


async def cycle_start(db, device_id):
    """The tag's last sale (start of the current cycle), or None if never sold:
    the later of its last move to Sold and its last Sale record."""
    from models.sales import Sale
    moved = (await db.execute(
        select(func.max(StageMovement.moved_at))
        .where(StageMovement.device_id == device_id, StageMovement.to_stage == DeviceStage.sold)
    )).scalar()
    sold = (await db.execute(select(func.max(Sale.sold_at)).where(Sale.device_id == device_id))).scalar()
    found = [x for x in (moved, sold) if x]
    return max(found) if found else None


def _spec(d) -> list:
    storage = d.hdd_summary or ((f"{d.storage_gb} GB {d.storage_type or ''}".strip()) if d.storage_gb else "")
    ram = d.ram_summary or (f"{d.ram_gb} GB {d.ram_type or ''}".strip() if d.ram_gb else "")
    rows = [("Make", d.brand), ("Model", d.model), ("CPU", d.cpu), ("Generation", d.generation),
            ("RAM", ram), ("Storage", storage),
            ("Display", f'{d.screen_size}"' if d.screen_size and str(d.screen_size).replace(".", "").isdigit()
             else d.screen_size),
            ("Touch", d.touch_type), ("Grade", getattr(d.grade, "value", d.grade)), ("Serial", d.serial_no)]
    return [{"k": k, "v": (str(v) if v not in (None, "") else "—")} for k, v in rows]


async def build(db, device: Device, page: str) -> dict:
    since = await cycle_start(db, device.id)

    pna_q = select(DevicePNAPart).where(DevicePNAPart.device_id == device.id, DevicePNAPart.is_active.is_(True))
    if since:
        pna_q = pna_q.where(DevicePNAPart.marked_at >= since)
    pna = [{"part_name": p.part_name, "part_category": p.part_category or "",
            "part_id": str(p.part_id) if p.part_id else "", "by": p.marked_by or "",
            "at": _fmt(p.marked_at, False)}
           for p in (await db.execute(pna_q.order_by(DevicePNAPart.marked_at))).scalars().all()]

    req_q = select(PartRequest).where(PartRequest.device_id == device.id, PartRequest.status != "cancelled")
    if since:
        req_q = req_q.where(PartRequest.created_at >= since)
    reqs = []
    for r in (await db.execute(req_q.order_by(PartRequest.created_at.desc()))).scalars().all():
        qty = r.qty_handed_over if r.status in ("handed_over", "received") and r.qty_handed_over else r.qty_requested
        kind = (r.request_type or "new").replace("_", " ").title()
        reqs.append({"id": str(r.id), "part_name": r.part_name, "qty": qty or 1, "status": r.status,
                     "status_label": ("Faulty – " if r.request_type == "faulty" and r.status == "requested" else "")
                                     + REQ_STATUS.get(r.status, (r.status or "").replace("_", " ").title()),
                     "type": kind, "at": _fmt(r.created_at, False), "by": r.engineer_name or r.requested_by or "",
                     "can_verify": r.status == "handed_over", "can_remove": r.status == "requested"})

    out = {"device_id": str(device.id), "barcode": device.barcode,
           "model": " ".join(x for x in (device.brand, device.model) if x) or "—",
           "stage": STAGE_LABELS.get(device.current_stage, getattr(device.current_stage, "value", "")),
           "sold_at": _fmt(since, False), "spec": _spec(device), "pna": pna, "requests": reqs}

    if page == "rma":
        from models.sales import Return, Sale
        ret = (await db.execute(select(Return).where(Return.device_id == device.id)
                                .order_by(Return.return_date.desc()).limit(1))).scalars().first()
        sale = (await db.execute(select(Sale).where(Sale.id == ret.sale_id))).scalar_one_or_none() \
            if ret and ret.sale_id else None
        out["return"] = {"reason": (ret.reason if ret else "") or "",
                         "condition": (ret.condition_on_return if ret else "") or "",
                         "notes": (ret.notes if ret else "") or "",
                         "return_date": _fmt(ret.return_date if ret else None, False),
                         "by": (ret.processed_by if ret else "") or "",
                         "invoice": (getattr(sale, "invoice_no", None) or "") if sale else "",
                         "complaint": (ret.complaint_text if ret else "") or "",
                         "sale_date": _fmt(sale.sold_at if sale else None, False)}
    else:
        fq = (select(StageMovement)
              .where(StageMovement.device_id == device.id, StageMovement.notes.ilike("%fail%"),
                     StageMovement.from_stage != StageMovement.to_stage)
              .order_by(StageMovement.moved_at.desc()))
        if since:
            fq = fq.where(StageMovement.moved_at >= since)
        fails = []
        for m in (await db.execute(fq)).scalars().all():
            fv = getattr(m.from_stage, "value", m.from_stage) or ""
            if fv not in _FAIL_FROM:
                continue        # e.g. the Final QC Fail Hold routing line repeats the same fail
            fails.append({"stage": STAGE_LABELS.get(m.from_stage, fv), "note": (m.notes or "").strip(),
                          "by": m.moved_by or "", "at": _fmt(m.moved_at)})
        out["fails"] = fails
    return out
