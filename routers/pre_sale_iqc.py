"""Pre-Sale IQC (2026-10-29): a last inspection of Ready for Sale tags before
they are sold.

Queue (2026-10-29): Ready for Sale Tags' bulk "Assign to Pre-Sale" puts tags
in the queue — a Pre-Sale IQC WorkID (stage "psiqc", work_id PSQC-…) with
status "pending" and no engineer. Nothing changes on Ready for Sale. The
Pre-Sale IQC page lists only queued tags (any Pre-Sale IQC WorkID pending,
in progress or completed) with the Ready for Sale Tags table's filters and
rows (routers/sales.py ready_feed(psiqc=True)), four tiles (Assigned /
Completed / Part Requested / Part Verified, each filters the table) and its
own Action column, following the L1/L2 flow:

  Start          takes the queued WorkID: in_progress, assigned to the user
                 (a new WorkID when the last one is completed — "Start
                 again"). It shows on WorkID Status as stage "Pre-Sale IQC".
  Request Part   opens the tag's Device Detail, where parts are requested
                 and verified exactly as from L1/L2 (the request attaches to
                 the open PSQC WorkID).
  Mark Complete  same rules as L1/L2's: open PNA parts block it; parts
                 handed over but not verified are verified, parts never
                 handed over are cancelled; the WorkID completes. The tag
                 stays in Ready for Sale.
  Cancel (x)     undoes Start: the WorkID goes back to the queue (pending,
                 no engineer) and its part requests that were never handed
                 over are cancelled.

Parts Requested column: the tag's part requests raised on its Pre-Sale IQC
WorkIDs, as a clickable count + Verified / Pending badge; the modal lists
them.

Module key "pre_sale_iqc" — OFF by default for every role
(models/role_permissions.py DEFAULT_DISABLED_MODULES).
"""
from datetime import datetime
from html import escape

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_current_user, require_module_perm, verify_csrf
from database import get_db
from models.device import Device, DeviceStage
from models.part_request import PartRequest
from models.user import User
from models.work_order import WorkOrder
from services.audit_engine import audit
from utils.timezone import app_now

router = APIRouter(tags=["pre_sale_iqc"])

MODULE = "pre_sale_iqc"
STAGE_CODE = "psiqc"          # WorkOrder.stage (String(5))
WID_PREFIX = "PSQC-"          # WorkOrder.work_id prefix (12 chars total)
LABEL = "Pre-Sale IQC"

view_perm = require_module_perm(MODULE, "enable")
edit_perm = require_module_perm(MODULE, "edit")

# A tag is in the Pre-Sale IQC queue while it has a WorkID in one of these.
QUEUE_STATUSES = ("pending", "in_progress", "completed")
TILES = ("assigned", "completed", "requested", "verified")
VIEWS = ("assigned", "completed")    # the page's two tabs


def queue_device_ids():
    """SQL: ids of the tags in the Pre-Sale IQC queue."""
    return (select(WorkOrder.device_id)
            .where(WorkOrder.stage == STAGE_CODE, WorkOrder.status.in_(QUEUE_STATUSES)))


def part_state(prs) -> str:
    """'' (no parts), 'pending', 'handed_over' or 'verified' — the Parts
    Requested badge."""
    if not prs:
        return ""
    if all(p.status == "received" for p in prs):
        return "verified"
    if all(p.status in ("received", "handed_over") for p in prs):
        return "handed_over"
    return "pending"


async def tile_sets(db, device_ids):
    """For the queued tags in view: (counts, {tile: set(device_id)}).
    Assigned = queued, latest WorkID not completed (the Assigned tab);
    Completed = latest WorkID completed (the Completed tab);
    Part Requested = parts not all verified yet (Pending / Handed Over);
    Part Verified = every part verified — both within the Assigned tab only.
    Parts = the latest WorkID's."""
    state, parts = await psiqc_state_map(db, device_ids)
    sets = {k: set() for k in TILES}
    for did in device_ids:
        wo = state.get(did)
        if wo is None or wo.status not in QUEUE_STATUSES:
            continue
        if wo.status == "completed":
            sets["completed"].add(did)
            continue                 # part tiles count the Assigned tab only (2026-10-29)
        sets["assigned"].add(did)
        st = part_state(parts.get(did))
        if st in ("pending", "handed_over"):
            sets["requested"].add(did)
        elif st == "verified":
            sets["verified"].add(did)
    return {k: len(v) for k, v in sets.items()}, sets


async def assigned_tag_count(db, lo=None, hi=None) -> int:
    """Tags in the Pre-Sale IQC page's Assigned table right now: Ready for
    Sale, not trashed (As-Is sub-lot tags included, 2026-12-11), queued and latest WorkID not
    completed — the same rows as ready_feed(psiqc=True). With lo/hi, only
    tags whose current Pre-Sale IQC WorkID was created (moved from Ready for
    Sale) in that window. WorkID Status's Pre-Sale IQC tile shows it as
    "Moved" (2026-10-30)."""
    from sqlalchemy import or_
    from models.lot import Lot
    ids = (await db.execute(
        select(Device.id).join(Lot, Device.lot_id == Lot.id)
        .where(Device.current_stage == DeviceStage.ready_to_sale, Device.is_trashed == False,  # noqa: E712
               Device.id.in_(queue_device_ids())))).scalars().all()   # As-Is sub-lot tags count too (2026-12-11)
    _counts, sets = await tile_sets(db, ids)
    if lo is None and hi is None:
        return len(sets["assigned"])
    state, _parts = await psiqc_state_map(db, list(sets["assigned"]))
    lo, hi = lo or datetime.min, hi or datetime.max
    return sum(1 for did in sets["assigned"]
               if state.get(did) is not None and state[did].created_at
               and lo <= state[did].created_at <= hi)


def _esc(v):
    return escape(str(v)) if v is not None else ""


async def psiqc_result_map(db, state: dict) -> dict:
    """{device_id: "pass" | "fail" | "pass_old"} for tags whose latest
    Pre-Sale QC WorkID is completed — the result picked in Mark Complete
    (2026-11-03), read from that WorkID's PRE_SALE_IQC_COMPLETED audit entry.
    "pass_old" (2026-12-01, Pankaj): completed before Pass / Fail existed, so
    no result was saved — counted and shown as Pass (the tag stayed in Ready
    for Sale)."""
    import json as _json
    from models.engines import AuditLog
    done = {str(did): wo.work_id for did, wo in state.items() if wo is not None and wo.status == "completed"}
    out: dict = {}
    if not done:
        return out
    keys = list(done)
    for i in range(0, len(keys), 2000):
        for rid, nv in (await db.execute(
                select(AuditLog.record_id, AuditLog.new_value)
                .where(AuditLog.action == "PRE_SALE_IQC_COMPLETED", AuditLog.record_id.in_(keys[i:i + 2000]))
                .order_by(AuditLog.timestamp.asc()))).all():
            try:
                v = _json.loads(nv or "{}") or {}
            except (TypeError, ValueError):
                continue
            if v.get("work_id") == done.get(rid) and v.get("result") in ("pass", "fail"):
                out[rid] = v["result"]
    for rid in done:
        out.setdefault(rid, "pass_old")
    return out


OLD_PASS_TITLE = "Completed before Pass/Fail existed — counted as Pass"


async def psiqc_state_map(db: AsyncSession, device_ids):
    """({device_id: latest Pre-Sale IQC WorkOrder or None},
        {device_id: [PartRequests on that latest WorkID, not cancelled]}).
    Latest only (2026-10-29): a tag assigned again after a completed
    Pre-Sale IQC starts fresh — the old round's parts stay on the old
    WorkID (and in Device Detail), not in this table."""
    state, parts = {}, {}
    ids = [d for d in device_ids if d]
    if not ids:
        return state, parts
    wos = (await db.execute(
        select(WorkOrder).where(WorkOrder.device_id.in_(ids), WorkOrder.stage == STAGE_CODE)
        .order_by(WorkOrder.created_at.asc())
    )).scalars().all()
    for wo in wos:
        state[wo.device_id] = wo                      # latest wins (ascending order)
    wo_ids = [wo.id for wo in state.values()]
    if wo_ids:
        for pr in (await db.execute(
            select(PartRequest).where(PartRequest.work_order_id.in_(wo_ids),
                                      PartRequest.status != "cancelled")
            .order_by(PartRequest.created_at.asc())
        )).scalars().all():
            parts.setdefault(pr.device_id, []).append(pr)
    return state, parts


def _parts_badge(prs) -> str:
    """Three states (2026-10-29): Verified = every part verified as fitted;
    Handed Over = the rest are all handed over, waiting for Verify (Device
    Detail) or Mark Complete; Pending = something not handed over yet."""
    st = part_state(prs)
    if st == "verified":
        return '<span class="badge bg-success ms-1">Verified</span>'
    if st == "handed_over":
        return ('<span class="badge bg-primary ms-1" title="Handed over — Verify on Device Detail, '
                'or Mark Complete verifies it">Handed Over</span>')
    return '<span class="badge bg-warning text-dark ms-1">Pending</span>'


def psiqc_parts_cell(barcode, prs) -> str:
    """Parts Requested column: clickable count + Pending / Handed Over /
    Verified badge."""
    if not prs:
        return '<span class="text-muted">—</span>'
    n = len(prs)
    badge = _parts_badge(prs)
    return (f'<span class="text-nowrap"><button type="button" class="btn btn-link btn-sm p-0 fw-bold psiqc-parts-btn" '
            f'data-barcode="{_esc(barcode)}" title="List the parts requested">{n}</button>{badge}</span>')


def psiqc_action_cell(barcode, wo, can_edit) -> str:
    """Action column: Start, or Mark Complete / Request Part / Cancel while
    started, or the Completed badge."""
    bc = _esc(barcode)
    if wo is not None and wo.status == "completed":
        when = wo.completed_at.strftime("%d-%m-%Y") if wo.completed_at else ""
        out = f'<span class="badge bg-success">Completed {when}</span>'
        if can_edit:
            out += (f'<button type="button" class="btn btn-sm btn-outline-primary py-0 ms-1 psiqc-start-btn" '
                    f'data-barcode="{bc}" title="Start a new Pre-Sale IQC on this tag">Start again</button>')
        return f'<div class="d-flex gap-1 flex-nowrap text-nowrap align-items-center">{out}</div>'
    started = wo is not None and wo.status == "in_progress"      # pending = queued, not started
    if not can_edit:
        return ('<span class="badge bg-info text-dark">Started</span>' if started
                else '<span class="text-muted">—</span>')
    if not started:
        return (f'<button type="button" class="btn btn-sm btn-primary psiqc-start-btn" data-barcode="{bc}">'
                '<i class="bi bi-play-fill"></i> Start</button>')
    who = _esc(wo.assigned_name or wo.assigned_username or "")
    return (
        '<div class="d-flex gap-1 flex-nowrap text-nowrap align-items-center">'
        f'<button type="button" class="btn btn-sm btn-success psiqc-complete-btn" data-barcode="{bc}" '
        f'title="Started by {who}">Mark Complete</button>'
        f'<a href="/devices/{bc}#parts" class="btn btn-sm" style="background-color:var(--bs-warning, #ffc107);color:#000;border-color:var(--bs-warning, #ffc107);" '
        'title="Request or verify parts on the tag\'s detail page"><i class="bi bi-bag-plus"></i> Request Part</a>'
        f'<button type="button" class="btn btn-sm btn-outline-danger psiqc-cancel-btn" data-barcode="{bc}" '
        'title="Cancel this Pre-Sale IQC (back to Start; part requests not yet handed over are cancelled)">'
        '<i class="bi bi-x-lg"></i></button>'
        '</div>')


async def _device(db, barcode) -> Device:
    d = (await db.execute(select(Device).where(Device.barcode == (barcode or "").strip()))).scalar_one_or_none()
    if d is None:
        raise HTTPException(404, "Tag not found")
    return d


async def _open_wo(db, device_id, statuses=("in_progress",)):
    """The tag's newest Pre-Sale IQC WorkID in `statuses` (default: started)."""
    return (await db.execute(
        select(WorkOrder).where(WorkOrder.device_id == device_id, WorkOrder.stage == STAGE_CODE,
                                WorkOrder.status.in_(statuses))
        .order_by(WorkOrder.created_at.desc())
    )).scalars().first()


# ── Page + feed ─────────────────────────────────────────────────────────────
@router.get("/pre-sale-iqc", response_class=HTMLResponse)
async def pre_sale_iqc_page(request: Request, db: AsyncSession = Depends(get_db),
                            current_user: User = Depends(view_perm)):
    from routers.sales import _ready_page
    # Assigned By filter options (2026-12-11): everyone who has put a tag in Pre-Sale QC.
    names = [u for (u,) in (await db.execute(
        select(WorkOrder.created_by).where(WorkOrder.stage == STAGE_CODE, WorkOrder.created_by.isnot(None))
        .distinct())).all() if u]
    full = dict((await db.execute(select(User.username, User.full_name)
                                  .where(User.username.in_(names or [""])))).all())
    opts = sorted(((u, full.get(u) or u) for u in names), key=lambda x: x[1].lower())
    return await _ready_page(request, db, current_user, "sales/ready_list.html",
                             extra={"psiqc": True, "pm": MODULE, "psiqc_tiles": TILES, "assigned_by_opts": opts})


@router.get("/pre-sale-iqc/data")
async def pre_sale_iqc_data(request: Request, draw: int = 1, start: int = 0, length: int = 25,
                            entity: str = "", touch: str = "", device_type: str = "",
                            availability: str = "", grade: str = "", tile: str = "", view: str = "",
                            db: AsyncSession = Depends(get_db),
                            current_user: User = Depends(view_perm)):
    """Queued tags only; `view` = the tab (assigned / completed), `tile`
    (requested / verified …) narrows it further."""
    from routers.sales import ready_feed
    return await ready_feed(request, draw, start, length, entity, touch, device_type, availability,
                            grade, db, current_user, psiqc=True,
                            psiqc_tile=tile if tile in TILES else "",
                            psiqc_view=view if view in VIEWS else "")


# ── Assign to Pre-Sale (Ready for Sale Tags bulk action, 2026-10-29) ────────
# Every way into Pre-Sale QC (2026-11-22, Pankaj) - Ready for Sale "Assign to
# Pre-Sale", Sales Coordinator "Send to Pre-Sale" / "Add Tags", Production
# Manager Move to Stage, this page's Add Tag - checks the tag is in Ready for
# Sale and in the Showroom, and puts it there when it isn't. A tag from ANY
# stage or location is accepted (Pankaj: work must not stop); the stage move
# and the location move are each recorded in the tag's history.
async def _showroom_location_id(db):
    """SHOWROOM-FLOOR (the Ready for Sale default), else any active Showroom location."""
    from models.location import StorageLocation, ZoneType
    sid = (await db.execute(select(StorageLocation.id).where(
        StorageLocation.unit_id == "SHOWROOM-FLOOR"))).scalar()
    if sid is None:
        sid = (await db.execute(select(StorageLocation.id).where(
            StorageLocation.zone == ZoneType.showroom, StorageLocation.is_active.isnot(False))
            .limit(1))).scalar()
    return sid


async def prepare_for_pre_sale(db, device, user, via: str) -> tuple:
    """Put `device` in Ready for Sale and in the Showroom before it is queued.
    Returns (ok, reason, changes) - changes lists "stage" / "location" when
    either was changed. Any stage is accepted, so ok is always True."""
    from models.device import StageMovement
    from models.location import DeviceLocationLog, LocationAction, StorageLocation, ZoneType
    from services.work_order_close import reassign_open_work_orders
    st = device.current_stage
    now = app_now()
    changes = []
    if st != DeviceStage.ready_to_sale:
        prev_mv = (await db.execute(select(StageMovement).where(
            StageMovement.device_id == device.id, StageMovement.to_stage == st,
            StageMovement.exited_at.is_(None)).order_by(StageMovement.moved_at.desc()))).scalars().first()
        if prev_mv:
            prev_mv.exited_at = now
        device.current_stage = DeviceStage.ready_to_sale
        device.updated_at = now
        db.add(StageMovement(device_id=device.id, from_stage=st, to_stage=DeviceStage.ready_to_sale,
                             moved_by=user.username, notes=f"Moved to Ready for Sale for Pre-Sale QC ({via})"))
        await reassign_open_work_orders(db, device.id)      # taken off its repair engineer
        changes.append("stage")
    # Location: the latest location log, else Device.location_id.
    cur = (await db.execute(select(DeviceLocationLog.location_id).where(
        DeviceLocationLog.device_id == device.id).order_by(DeviceLocationLog.logged_at.desc()).limit(1))).scalar()
    cur = cur or device.location_id
    zone = (await db.execute(select(StorageLocation.zone).where(StorageLocation.id == cur))).scalar() if cur else None
    if zone != ZoneType.showroom:
        sid = await _showroom_location_id(db)
        if sid:
            db.add(DeviceLocationLog(device_id=device.id, location_id=sid, action=LocationAction.moved,
                                     actor_id=user.id, actor_name=user.full_name or user.username,
                                     notes=f"Moved to Showroom for Pre-Sale QC ({via})"))
            device.location_id = sid
            changes.append("location")
    return True, "", changes


async def queue_for_pre_sale(db, device, user, via: str, notes=None) -> tuple:
    """Ready for Sale + Showroom (prepare_for_pre_sale), then one pending,
    unassigned PSQC- WorkID unless the tag is already queued. Returns
    (queued_now, changes). Used by the Customise modal (2026-11-22)."""
    from routers.repair import _create_work_order_with_unique_id
    _ok, _why, changes = await prepare_for_pre_sale(db, device, user, via)
    already = (await db.execute(select(WorkOrder.id).where(
        WorkOrder.device_id == device.id, WorkOrder.stage == STAGE_CODE,
        WorkOrder.status.in_(["pending", "in_progress"])))).scalars().first()
    if already:
        return False, changes
    await _create_work_order_with_unique_id(
        db, WID_PREFIX, device_id=device.id, barcode=device.barcode, stage=STAGE_CODE,
        status="pending", assigned_at=app_now(), notes=notes,
        requested_by_name=user.full_name or user.username, created_by=user.username)
    return True, changes


@router.post("/pre-sale-iqc/assign", dependencies=[Depends(verify_csrf)])
async def pre_sale_iqc_assign(request: Request, barcodes: str = Form(""), notes: str = Form(""),
                              db: AsyncSession = Depends(get_db),
                              current_user: User = Depends(get_current_user)):
    """2026-11-22: a tag not in Ready for Sale is moved there and a tag not in
    the Showroom is moved to the Showroom first (prepare_for_pre_sale) - from
    any stage or location, nothing is refused.
    Open to everyone who can see Ready for Sale (2026-10-30 — that page
    is itself any signed-in user), not only Pre-Sale IQC roles.
    Queue the ticked Ready for Sale tags for Pre-Sale IQC: one pending,
    unassigned PSQC- WorkID each. Tags already queued (pending / in
    progress) are skipped; a tag whose last Pre-Sale IQC is completed gets
    a new WorkID — a fresh start (back in the Assigned tab, no old parts).
    Nothing else about the tag changes. notes (2026-11-14): optional text
    from the assign modal, kept on each new WorkID (WorkOrder.notes)."""
    from routers.repair import _create_work_order_with_unique_id
    notes = (notes or "").strip()[:2000] or None
    bcs = _barcode_list(barcodes)
    devs = {}
    for i in range(0, len(bcs), 5000):
        for d in (await db.execute(select(Device).where(Device.barcode.in_(bcs[i:i + 5000])))).scalars().all():
            devs[d.barcode] = d
    queued = set()
    ids = [d.id for d in devs.values()]
    for i in range(0, len(ids), 5000):
        queued |= set((await db.execute(select(WorkOrder.device_id).where(
            WorkOrder.device_id.in_(ids[i:i + 5000]), WorkOrder.stage == STAGE_CODE,
            WorkOrder.status.in_(["pending", "in_progress"])))).scalars().all())
    now = app_now()
    out = {"assigned": [], "already": [], "not_ready": [], "not_found": [], "moved": [], "relocated": []}
    reasons = {}
    for bc in bcs:
        d = devs.get(bc)
        if d is None:
            out["not_found"].append(bc)
            continue
        ok, why, changes = await prepare_for_pre_sale(db, d, current_user, "Pre-Sale queue")
        if not ok:
            out["not_ready"].append(bc)
            reasons[bc] = why
            continue
        if "stage" in changes:
            out["moved"].append(bc)
        if "location" in changes:
            out["relocated"].append(bc)
        if d.id in queued:
            out["already"].append(bc)
        else:
            await _create_work_order_with_unique_id(
                db, WID_PREFIX, device_id=d.id, barcode=d.barcode, stage=STAGE_CODE,
                status="pending", assigned_at=now, notes=notes,
                requested_by_name=current_user.full_name or current_user.username,
                created_by=current_user.username)
            queued.add(d.id)
            out["assigned"].append(bc)
    if out["assigned"]:
        await audit(db, user=current_user, action="PRE_SALE_IQC_ASSIGNED", table_name="work_orders",
                    record_id=f"{len(out['assigned'])} tags",
                    new_value={"tags": out["assigned"][:500], "count": len(out["assigned"]),
                               **({"notes": notes} if notes else {})}, request=request)
    await db.commit()
    return JSONResponse({"ok": True, **{k: len(v) for k, v in out.items()},
                         "not_ready_tags": out["not_ready"][:50], "not_found_tags": out["not_found"][:50],
                         # for the Pre-Sale page's Add Tag modal (2026-11-22)
                         "already_tags": out["already"][:200], "assigned_tags": out["assigned"][:500],
                         "moved_tags": out["moved"][:500], "relocated_tags": out["relocated"][:500],
                         "not_ready_reasons": reasons})


@router.get("/pre-sale-iqc/tag-state")
async def pre_sale_iqc_tag_state(barcode: str = Query(...), db: AsyncSession = Depends(get_db),
                                 current_user: User = Depends(get_current_user)):
    """Add Tags modal (2026-12-11, Pankaj): where a tag stands in Pre-Sale QC,
    from its latest PSQC- WorkID — "new" (never), "queued" / "started" (already
    in), or "completed" (goes to the Start Again table; adding it opens a
    fresh WorkID, so it lands in Assigned to be started again)."""
    d = (await db.execute(select(Device).where(Device.barcode == (barcode or "").strip()))).scalar_one_or_none()
    if d is None:
        return JSONResponse({"state": "unknown"})
    wo = (await db.execute(select(WorkOrder).where(WorkOrder.device_id == d.id, WorkOrder.stage == STAGE_CODE)
                           .order_by(WorkOrder.created_at.desc()).limit(1))).scalar_one_or_none()
    if wo is None:
        return JSONResponse({"state": "new"})
    state = {"completed": "completed", "pending": "queued", "in_progress": "started"}.get(wo.status, "new")
    return JSONResponse({"state": state, "work_id": wo.work_id,
                         "completed_at": wo.completed_at.strftime("%d-%m-%Y %H:%M") if wo.completed_at else "",
                         "by": wo.assigned_name or wo.assigned_username or ""})


@router.get("/pre-sale-iqc/parts")
async def pre_sale_iqc_parts(barcode: str = Query(...), db: AsyncSession = Depends(get_db),
                             current_user: User = Depends(view_perm)):
    """Parts Requested modal: the tag's requests on its Pre-Sale IQC WorkIDs."""
    d = await _device(db, barcode)
    _state, parts = await psiqc_state_map(db, [d.id])
    status_label = {"requested": "Requested", "handed_over": "Handed Over", "received": "Verified",
                    "not_in_stock": "Not In Stock", "procure": "Sent for Sourcing"}
    return JSONResponse({"barcode": d.barcode, "parts": [{
        "part_name": p.part_name, "make": p.part_make or "", "model": p.part_model or "",
        "type": {"replace": "Replace", "new": "New", "faulty": "Faulty"}.get(p.request_type, p.request_type or ""),
        "qty": p.qty_handed_over or p.qty_requested or 1,
        "status": status_label.get(p.status, p.status), "verified": p.status == "received",
        "requested_by": p.engineer_name or p.requested_by or "",
        "requested_at": p.created_at.strftime("%d-%m-%Y %H:%M") if p.created_at else "",
    } for p in parts.get(d.id, [])]})


# ── Actions ─────────────────────────────────────────────────────────────────
@router.post("/pre-sale-iqc/start", dependencies=[Depends(verify_csrf)])
async def pre_sale_iqc_start(request: Request, barcode: str = Form(...),
                             db: AsyncSession = Depends(get_db),
                             current_user: User = Depends(edit_perm)):
    d = await _device(db, barcode)
    if d.current_stage != DeviceStage.ready_to_sale:
        return JSONResponse({"ok": False, "error": f"{d.barcode} is not in Ready for Sale."}, status_code=400)
    wo = await _open_wo(db, d.id, ("in_progress", "pending"))
    if wo is not None and wo.status == "pending":
        # Take the queued WorkID (2026-10-29).
        now = app_now()
        wo.status, wo.started_at, wo.assigned_at = "in_progress", now, now
        wo.assigned_user_id, wo.assigned_username = current_user.id, current_user.username
        wo.assigned_name = current_user.full_name
        wo.assigned_role = getattr(current_user.role, "value", current_user.role)
        await audit(db, user=current_user, action="PRE_SALE_IQC_STARTED", table_name="work_orders",
                    record_id=str(d.id), new_value={"barcode": d.barcode, "work_id": wo.work_id},
                    request=request)
        await db.commit()
    elif wo is None:
        from routers.repair import _create_work_order_with_unique_id
        now = app_now()
        wo = await _create_work_order_with_unique_id(
            db, WID_PREFIX, device_id=d.id, barcode=d.barcode, stage=STAGE_CODE,
            assigned_role=getattr(current_user.role, "value", current_user.role),
            assigned_user_id=current_user.id, assigned_username=current_user.username,
            assigned_name=current_user.full_name, status="in_progress",
            assigned_at=now, started_at=now,
            requested_by_name=current_user.full_name or current_user.username,
            created_by=current_user.username)
        await audit(db, user=current_user, action="PRE_SALE_IQC_STARTED", table_name="work_orders",
                    record_id=str(d.id), new_value={"barcode": d.barcode, "work_id": wo.work_id},
                    request=request)
        await db.commit()
    return JSONResponse({"ok": True, "work_id": wo.work_id})


@router.get("/pre-sale-iqc/complete-precheck")
async def pre_sale_iqc_precheck(barcode: str = Query(...), db: AsyncSession = Depends(get_db),
                                current_user: User = Depends(view_perm)):
    """Mark Complete's warning step — same lists as L1/L2's
    /repair/l1l2-complete-precheck, plus the open PNA parts that block it."""
    from models.pna_part import DevicePNAPart
    from routers.repair import _mark_complete_open_parts
    d = await _device(db, barcode)
    to_verify, to_cancel = await _mark_complete_open_parts(db, d.id)
    pna = (await db.execute(select(DevicePNAPart.part_name).where(
        DevicePNAPart.device_id == d.id, DevicePNAPart.is_active.is_(True)))).scalars().all()
    return JSONResponse({
        "pna": sorted(pna),
        "to_verify": [{"part_name": p.part_name, "qty": p.qty_handed_over} for p in to_verify],
        "to_cancel": [{"part_name": p.part_name} for p in to_cancel],
    })


async def _complete_one(db, request, current_user, d, wo, to_verify, to_cancel, now,
                        result=None, reason=None, category=None):
    """Close one tag's Pre-Sale IQC (no commit): verify handed-over parts,
    cancel never-handed-over requests, complete the WorkID, audit.
    Fail (2026-11-23, Pankaj): routed by its category exactly like Final QC
    Fail — Hardware -> L1/L2 (its last L1/L2 engineer, else Production
    Manager / trc_production), Software -> Stress, Cosmetic -> Cosmetic.
    Returns None, or why a failed tag stayed in Ready for Sale."""
    for pr in to_verify:
        pr.status, pr.actioned_at, pr.actioned_by = "received", now, current_user.username
    for pr in to_cancel:
        pr.status, pr.actioned_at, pr.actioned_by = "cancelled", now, current_user.username
    if to_verify:
        await audit(db, user=current_user, action="PART_AUTO_VERIFIED_ON_COMPLETE", table_name="part_requests",
                    record_id=str(d.id), new_value={"barcode": d.barcode, "from": "pre_sale_iqc",
                                                    "parts": [p.part_name for p in to_verify]}, request=request)
        # Same as Verify on Device Detail for a tag past Final QC: no Final QC
        # pass is coming, so verified RAM / Hard Drive changes are written onto
        # the tag's spec now (services/parts_changed.py) and show green.
        from services.parts_changed import apply_spec_changes_if_verified_late
        await db.flush()
        await apply_spec_changes_if_verified_late(db, d, current_user, request)
    if to_cancel:
        await audit(db, user=current_user, action="PART_AUTO_CANCELLED_ON_COMPLETE", table_name="part_requests",
                    record_id=str(d.id), new_value={"barcode": d.barcode, "from": "pre_sale_iqc",
                                                    "parts": [p.part_name for p in to_cancel]}, request=request)
    wo.status, wo.completed_at = "completed", now
    await audit(db, user=current_user, action="PRE_SALE_IQC_COMPLETED", table_name="work_orders",
                record_id=str(d.id), new_value={"barcode": d.barcode, "work_id": wo.work_id,
                                                "verified": len(to_verify), "cancelled": len(to_cancel),
                                                # Pre-Sale QC result (2026-11-03): Pass / Fail picked
                                                # in Mark Complete, and the reason when Fail.
                                                **({"result": result} if result else {}),
                                                **({"category": category} if category else {}),
                                                **({"reason": reason} if reason else {})},
                request=request)
    if result == "fail" and category:
        from routers.cosmetic import _route_failed_device
        await db.flush()
        return await _route_failed_device(
            db, d, current_user, f" — {reason}" if reason else "", reason=category, label="Pre-Sale QC Fail")
    return None


def _fail_check(result, category):
    """Pass / Fail required; Fail needs one of Final QC's fail categories
    (Hardware / Software / Cosmetic). Returns an error text or None."""
    from routers.cosmetic import FAIL_REASON_TO_DEPT
    if result not in ("pass", "fail"):
        return "Pick Pass or Fail."
    if result == "fail" and category not in FAIL_REASON_TO_DEPT:
        return "Pick the Fail category (Hardware, Software or Cosmetic)."
    return None


def _moved_label(d):
    from models.device import STAGE_LABELS
    return STAGE_LABELS.get(d.current_stage, str(getattr(d.current_stage, "value", d.current_stage)))


@router.post("/pre-sale-iqc/complete", dependencies=[Depends(verify_csrf)])
async def pre_sale_iqc_complete(request: Request, barcode: str = Form(...),
                                result: str = Form(default=""), reason: str = Form(default=""),
                                category: str = Form(default=""),
                                db: AsyncSession = Depends(get_db),
                                current_user: User = Depends(edit_perm)):
    """Same rules as L1/L2 Mark Complete (routers/repair.py
    l1l2_complete_to_stress): open PNA parts block it; handed-over parts are
    verified, never-handed-over requests cancelled. The tag stays in Ready
    for Sale; only the Pre-Sale IQC WorkID completes."""
    from models.pna_part import DevicePNAPart
    from routers.repair import _mark_complete_open_parts
    # Pass / Fail is required (2026-11-03); Fail needs a reason. The tag stays
    # in Ready for Sale either way; the result goes on the audit entry.
    result = (result or "").strip().lower()
    reason, category = (reason or "").strip(), (category or "").strip()
    err = _fail_check(result, category)
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=400)
    d = await _device(db, barcode)
    wo = await _open_wo(db, d.id)
    if wo is None:
        return JSONResponse({"ok": False, "error": "Start Pre-Sale IQC on this tag first."}, status_code=400)
    pna = (await db.execute(select(DevicePNAPart.part_name).where(
        DevicePNAPart.device_id == d.id, DevicePNAPart.is_active.is_(True)))).scalars().all()
    if pna:
        return JSONResponse({"ok": False, "error": (
            f"{d.barcode} has open PNA parts ({', '.join(sorted(pna))}) — remove them on the tag's "
            "detail page before Mark Complete.")}, status_code=400)
    to_verify, to_cancel = await _mark_complete_open_parts(db, d.id)
    stuck = await _complete_one(db, request, current_user, d, wo, to_verify, to_cancel, app_now(),
                                result=result, reason=reason[:500] if result == "fail" and reason else None,
                                category=category if result == "fail" else None)
    await db.commit()
    return JSONResponse({"ok": True, "result": result, "verified": len(to_verify), "cancelled": len(to_cancel),
                         **({"moved_to": _moved_label(d), "kept": stuck} if result == "fail" else {})})


# ── Bulk Complete (2026-10-29): the ticked tags, same rules and prompt ─────
def _barcode_list(raw) -> list:
    return list(dict.fromkeys(b.strip() for b in (raw or "").replace("\n", ",").split(",") if b.strip()))


async def _bulk_plan(db, barcodes):
    """Classify the ticked tags for Complete, in batches:
    ready = [(device, wo, to_verify, to_cancel)], plus the skipped groups.
    Not started (2026-12-11, Pankaj): a tag in Ready for Sale that is not
    started (queued WorkID, or none) is no longer skipped — it goes in ready
    with wo=None (or its queued WorkID) and bulk Complete starts it itself.
    Only tags no longer in Ready for Sale are skipped as "not_ready"."""
    from models.pna_part import DevicePNAPart
    devs = {}
    for i in range(0, len(barcodes), 5000):
        for d in (await db.execute(select(Device).where(Device.barcode.in_(barcodes[i:i + 5000])))).scalars().all():
            devs[d.barcode] = d
    ids = [d.id for d in devs.values()]
    wo_by, pna_by, prs_by = {}, {}, {}
    for i in range(0, len(ids), 5000):
        chunk = ids[i:i + 5000]
        for wo in (await db.execute(
            select(WorkOrder).where(WorkOrder.device_id.in_(chunk), WorkOrder.stage == STAGE_CODE,
                                    WorkOrder.status.in_(("in_progress", "pending")))
            .order_by(WorkOrder.created_at.asc()))).scalars().all():
            cur = wo_by.get(wo.device_id)
            if cur is None or cur.status != "in_progress" or wo.status == "in_progress":
                wo_by[wo.device_id] = wo                   # newest open wins; started beats queued
        for did, name in (await db.execute(select(DevicePNAPart.device_id, DevicePNAPart.part_name).where(
                DevicePNAPart.device_id.in_(chunk), DevicePNAPart.is_active.is_(True)))).all():
            pna_by.setdefault(did, []).append(name)
        for pr in (await db.execute(select(PartRequest).where(
                PartRequest.device_id.in_(chunk), PartRequest.status.in_(["handed_over", "requested"])))).scalars().all():
            prs_by.setdefault(pr.device_id, []).append(pr)
    plan = {"ready": [], "not_started": [], "pna": [], "not_found": []}
    for bc in barcodes:
        d = devs.get(bc)
        wo = wo_by.get(d.id) if d is not None else None
        if d is None:
            plan["not_found"].append(bc)
        elif (wo is None or wo.status != "in_progress") and d.current_stage != DeviceStage.ready_to_sale:
            plan["not_started"].append(bc)                 # not started and no longer in Ready for Sale
        elif pna_by.get(d.id):
            plan["pna"].append((bc, sorted(pna_by[d.id])))
        else:
            prs = prs_by.get(d.id, [])
            plan["ready"].append((d, wo, [p for p in prs if p.status == "handed_over"],
                                  [p for p in prs if p.status == "requested"]))
    return plan


async def _auto_start(db, request, current_user, d, wo, now):
    """Bulk Complete on a tag not started yet (2026-12-11, Pankaj): start it
    for the person completing it, the same as Start does (take the queued
    WorkID, or open a new one), no commit. Audited as started, bulk."""
    role = getattr(current_user.role, "value", current_user.role)
    if wo is not None:
        wo.status, wo.started_at, wo.assigned_at = "in_progress", now, now
        wo.assigned_user_id, wo.assigned_username = current_user.id, current_user.username
        wo.assigned_name, wo.assigned_role = current_user.full_name, role
    else:
        from routers.repair import _create_work_order_with_unique_id
        wo = await _create_work_order_with_unique_id(
            db, WID_PREFIX, device_id=d.id, barcode=d.barcode, stage=STAGE_CODE, assigned_role=role,
            assigned_user_id=current_user.id, assigned_username=current_user.username,
            assigned_name=current_user.full_name, status="in_progress", assigned_at=now, started_at=now,
            requested_by_name=current_user.full_name or current_user.username, created_by=current_user.username)
    await audit(db, user=current_user, action="PRE_SALE_IQC_STARTED", table_name="work_orders",
                record_id=str(d.id), new_value={"barcode": d.barcode, "work_id": wo.work_id, "by": "bulk_complete"},
                request=request)
    return wo


@router.post("/pre-sale-iqc/bulk-complete-precheck", dependencies=[Depends(verify_csrf)])
async def pre_sale_iqc_bulk_precheck(barcodes: str = Form(""), db: AsyncSession = Depends(get_db),
                                     current_user: User = Depends(edit_perm)):
    plan = await _bulk_plan(db, _barcode_list(barcodes))
    return JSONResponse({
        "ready": [{"barcode": d.barcode, "to_verify": [f"{p.part_name} ×{p.qty_handed_over}" for p in v],
                   "to_cancel": [p.part_name for p in c],
                   "auto_start": wo is None or wo.status != "in_progress"} for d, wo, v, c in plan["ready"]],
        "not_started": plan["not_started"],
        "pna": [{"barcode": bc, "parts": parts} for bc, parts in plan["pna"]],
        "not_found": plan["not_found"],
    })


@router.post("/pre-sale-iqc/bulk-complete", dependencies=[Depends(verify_csrf)])
async def pre_sale_iqc_bulk_complete(request: Request, barcodes: str = Form(""),
                                     result: str = Form(default=""), reason: str = Form(default=""),
                                     category: str = Form(default=""),
                                     db: AsyncSession = Depends(get_db),
                                     current_user: User = Depends(edit_perm)):
    """Complete every ticked tag that has no open PNA part (a tag not started
    yet is started first, 2026-12-11) —
    the same rules as the row's Mark Complete. Others are skipped and
    listed. Pass / Fail (2026-11-03) is required and applies to every tag
    completed; Fail needs a reason."""
    result = (result or "").strip().lower()
    reason, category = (reason or "").strip(), (category or "").strip()
    err = _fail_check(result, category)
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=400)
    plan = await _bulk_plan(db, _barcode_list(barcodes))
    now = app_now()
    verified = cancelled = started = 0
    moved, kept = {}, []
    for d, wo, to_verify, to_cancel in plan["ready"]:
        if wo is None or wo.status != "in_progress":
            wo = await _auto_start(db, request, current_user, d, wo, now)
            started += 1
        stuck = await _complete_one(db, request, current_user, d, wo, to_verify, to_cancel, now,
                                    result=result, reason=reason[:500] if result == "fail" and reason else None,
                                    category=category if result == "fail" else None)
        if result == "fail":
            if stuck:
                kept.append(d.barcode)
            else:
                moved[_moved_label(d)] = moved.get(_moved_label(d), 0) + 1
        verified += len(to_verify)
        cancelled += len(to_cancel)
    await db.commit()
    return JSONResponse({"ok": True, "result": result, "completed": len(plan["ready"]), "started": started,
                         "verified": verified,
                         "moved": moved, "kept": kept,
                         "cancelled": cancelled, "not_started": len(plan["not_started"]),
                         "pna": len(plan["pna"]), "not_found": len(plan["not_found"])})


@router.post("/pre-sale-iqc/cancel", dependencies=[Depends(verify_csrf)])
async def pre_sale_iqc_cancel(request: Request, barcode: str = Form(...),
                              db: AsyncSession = Depends(get_db),
                              current_user: User = Depends(edit_perm)):
    """Undo Start: the WorkID goes back to the queue (pending, no engineer)
    and its part requests never handed over are cancelled. Parts already
    handed over stay as they are (a physical part is out)."""
    d = await _device(db, barcode)
    wo = await _open_wo(db, d.id)
    if wo is None:
        return JSONResponse({"ok": True})
    now = app_now()
    res = await db.execute(
        update(PartRequest).where(PartRequest.work_order_id == wo.id, PartRequest.status == "requested")
        .values(status="cancelled", actioned_at=now, actioned_by=current_user.username))
    wo.status, wo.started_at = "pending", None
    wo.assigned_user_id = wo.assigned_username = wo.assigned_name = None
    await audit(db, user=current_user, action="PRE_SALE_IQC_CANCELLED", table_name="work_orders",
                record_id=str(d.id), new_value={"barcode": d.barcode, "work_id": wo.work_id,
                                                "requests_cancelled": res.rowcount or 0},
                request=request)
    await db.commit()
    return JSONResponse({"ok": True, "cancelled": res.rowcount or 0})


async def psiqc_notes_map(db: AsyncSession, device_ids) -> dict:
    """{str(device_id): notes} — the newest Pre-Sale IQC WorkID notes per tag
    (2026-11-14). "Start again" opens a WorkID without notes, so the newest
    WorkID that has notes is used."""
    out = {}
    ids = [d for d in device_ids if d]
    for i in range(0, len(ids), 5000):
        for did, n in (await db.execute(
                select(WorkOrder.device_id, WorkOrder.notes)
                .where(WorkOrder.device_id.in_(ids[i:i + 5000]), WorkOrder.stage == STAGE_CODE,
                       WorkOrder.notes.isnot(None), WorkOrder.notes != "")
                .order_by(WorkOrder.created_at.asc()))).all():
            out[str(did)] = n
    return out
