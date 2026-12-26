"""
WorkID Status — consolidated view of every WorkID (WorkOrder) with the tag's
Asset History (Stage/Completed Date/Assigned Engineer sourced from a
StageMovement — From/When/By respectively), an IQC→Final-QC timeline, and
filters (workid, tag number, engineer, date range).

Each WorkID is matched to ITS OWN StageMovement, not just the device's
overall latest one (2026-09-02 backfill): a WorkOrder is closed at almost
the same instant the movement that closes out its stage is recorded (see
routers/cosmetic.py advance_stage), so for a completed WorkOrder we pick the
StageMovement for that device whose moved_at is nearest to
WorkOrder.completed_at, out of ALL of that device's Asset History records —
not only its most recent one. A device with several WorkIDs across several
historical stages therefore shows each one's own correct Stage/Completed
Date/Engineer instead of every row collapsing onto the single latest
movement. A still-pending WorkOrder (no completed_at yet) has no closing
movement to match, so it falls back to the device's latest movement as the
best available "where things stand" hint.

2026-09-02 through 2026-09-24 this page also "backfilled" one row per
WorkOrder-less StageMovement (most StageMovements never get a WorkOrder —
bulk stage moves, IQC intake, Final QC pass/fail, etc.), so a tag that
completed a stage with no engineer assignment wasn't invisible here. Removed
2026-09-24 at the user's explicit request: matching a WorkOrder to "its own"
closing movement is inherently a single best-guess pick (closest StageMovement
by timestamp), and a WorkOrder that legitimately has TWO associated movements
(e.g. assignment-time + completion-time — repair.py's l1_pick "Picked by..."
vs. l1l2_complete_to_stress's closing movement) could only ever have one of
them matched, leaving the other to backfill in as a confusing "— No WorkID —"
duplicate of the real row right next to it. This page now shows exactly one
row per real WorkOrder — nothing else — trading away visibility into
WorkOrder-less transitions for never showing a phantom duplicate.

2026-09-19 — Aging/Completed Date redefined to be per-WorkID. Completed
Date only shows once the WorkID is genuinely done (WorkOrder.completed_at
set) -- a still-open WorkOrder (tag still with the same engineer, not yet
handed off to another stage/assignee) shows blank rather than falling back
to the device's latest, possibly-unrelated StageMovement as a "best guess".
Aging is a running day-count from Assigned Date: it keeps counting up every
day the WorkID stays open, then freezes at whatever it reached the moment
the WorkID is genuinely completed -- it is never blank.

"Exclude Admin" filter (2026-09-02) drops rows whose engineer (the
underlying StageMovement.moved_by / WorkOrder.assigned_username, not the
rendered display name) belongs to an admin-role User — resolved once per
request, not by string-matching a display name. CSV export (2026-09-02)
was narrowed to exactly Tag Number / Lot Number / Make / Model / Engineer
Name / Stage / Assigned Date / Completed Date; Lot Number is looked up once
across every device appearing in `items`.
"""
import asyncio
from bisect import bisect_left
from datetime import datetime, timedelta
from fastapi import APIRouter, Depends, Form, Request, Query
from fastapi.responses import HTMLResponse, StreamingResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, or_

from templates_config import templates
from database import get_db
from utils.timezone import app_now
from models.user import User, UserRole
from models.device import Device, DeviceStage, StageMovement, STAGE_LABELS, DROPDOWN_STAGES
from models.work_order import WorkOrder
from models.lot import Lot
from utils.stage_page_filters import live_tag_filters
from utils.attendance_groups import managed_usernames
from services.pna_lookup import active_pna_parts, pna_history
from auth.dependencies import get_current_user, verify_csrf

router = APIRouter(tags=["workid_status"])


def _chunks(ids, n=10000):
    """A query can carry at most 32,767 values: run big IN lists in batches
    (2026-10-29 — Export with no date range covers every tag)."""
    ids = list(ids)
    for i in range(0, len(ids), n):
        yield ids[i:i + n]


def _parse_date(s):
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(s.strip(), fmt)
        except (ValueError, AttributeError):
            pass
    return None


def _pna_fields(parts) -> dict:
    """PNA columns for one tag from its ACTIVE DevicePNAPart rows (may be empty)."""
    parts = list(parts or [])
    marked_by = []
    for p in parts:
        mb = (getattr(p, "marked_by", None) or "").strip()
        if mb and mb not in marked_by:
            marked_by.append(mb)
    times = [p.marked_at for p in parts if getattr(p, "marked_at", None)]
    return {
        "pna": bool(parts),
        "pna_parts": [p.part_name for p in parts if getattr(p, "part_name", None)],
        "pna_marked_by": ", ".join(marked_by),
        "pna_marked_at": max(times).strftime("%d-%m-%Y %H:%M") if times else "",
    }


def _pna_history_lines(parts, start, end) -> list:
    """PNA mark/clear events that overlap one WorkID's working window.

    A part counts for a WorkID when it was PNA at any moment between the
    WorkID's Assigned Date and its Completed Date (open-ended while ongoing) --
    i.e. while that engineer held the tag. `parts` are ALL DevicePNAPart rows of
    the tag, active or cleared. Returns display-ready dicts, oldest mark first."""
    lines = []
    for p in parts or []:
        marked = getattr(p, "marked_at", None)
        cleared = getattr(p, "cleared_at", None) if not getattr(p, "is_active", True) else None
        if start and cleared and cleared < start:
            continue          # cleared before this WorkID began
        if end and marked and marked > end:
            continue          # marked after this WorkID finished
        src = "L3/L4" if getattr(p, "source", "") == "l3l4" else "L1/L2"
        lines.append({
            "part": p.part_name,
            "source": src,
            "marked_by": (getattr(p, "marked_by", None) or "").strip(),
            "marked_at": marked.strftime("%d-%m-%Y %H:%M") if marked else "",
            "cleared_by": (getattr(p, "cleared_by", None) or "").strip() if cleared else "",
            "cleared_at": cleared.strftime("%d-%m-%Y %H:%M") if cleared else "",
            "active": bool(getattr(p, "is_active", True)),
        })
    return lines


def _pna_history_text(lines) -> str:
    """One CSV/plain-text cell: 'Part (L1/L2): marked by X dd-mm-yyyy hh:mm; cleared by Y ...' joined by ' | '."""
    out = []
    for l in lines:
        s = f"{l['part']} ({l['source']}): marked by {l['marked_by'] or '—'} {l['marked_at']}".rstrip()
        if l["cleared_at"] or l["cleared_by"]:
            s += f"; cleared by {l['cleared_by'] or '—'} {l['cleared_at']}".rstrip()
        else:
            s += "; still PNA"
        out.append(s)
    return " | ".join(out)


def _multi(value) -> list:
    """Split a comma-separated multiselect filter value into a list — same
    convention as routers/devices.py:_multi(), so the Stage filter here posts
    one comma-joined value via templates/_multiselect_filter.html instead of
    repeating the parameter."""
    if not value:
        return []
    if isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        raw = str(value).split(",")
    return [v.strip() for v in raw if v and str(v).strip()]


def _is_l3l4_request_movement(mv) -> bool:
    """True for the synthetic StageMovement repair.py:request_l3l4 writes on
    the L1/L2 engineer's side purely to move current_stage to L3 (so the tag
    drops off /repair/l1) — not a genuine stage completion. Excluded from
    movements_by_device so the ordinary else-branch matching below (closest
    StageMovement to a WorkOrder's own completed_at) never mismatches it to
    some other WorkOrder's completion just because it happens to be the
    nearest-in-time candidate — the L3L4- WorkOrder already shows this
    request under the assigned L3/L4 engineer via the handoff-stage branch
    above, so this movement carries no information not already shown there.

    NOTE: l1l2_complete_to_stress's "L1/L2 completed —..." movement is
    deliberately NOT excluded here (tried 2026-09-24, reverted) — unlike the
    request-side movement above, it IS the correct match for the plain L1/L2
    WorkOrder's own completion (closest StageMovement to WorkOrder.completed_at,
    matched by the ordinary else-branch below), so excluding it from
    movements_by_device entirely starved that match of its correct candidate
    and made the L1/L2 row fall back to displaying its earlier "Picked by..."
    movement instead — a real regression, confirmed via
    _verify_workid_status_l3l4_duplicate.py-style reproduction."""
    return bool(mv.notes) and mv.notes.startswith("Requested to L3/L4")


MAIN_ROW_CAP = 3000

# ── Scrap column / Scrap Type filter (2026-10-23) ───────────────────────────
# An L3/L4 engineer's Normal Scrap / Replacement Scrap (routers/repair.py
# l3l4_scrap) closes their L3L4- WorkID and writes the Asset History note
# "L3/L4 <type> — returned to L1/L2" in the same request. A WorkID's scrap
# decision = that note on the same tag within 10 seconds of its close time.
SCRAP_TYPES = {"normal": "Normal Scrap", "replacement": "Replacement Scrap"}
_SCRAP_WINDOW = timedelta(seconds=10)


# The Asset History note each scrap step writes (2026-10-27): L3/L4's scrap
# decision closes the L3L4- WorkID, and L1/L2's "Back to Inventory" for that
# tag (routers/repair.py back_to_production) closes the L1/L2 WorkID. Both
# count as Scrap, apart from Completed.
_SCRAP_NOTE_L34 = "L3/L4 {}"
_SCRAP_NOTE_L12 = "Back to Inventory \u2014 {}"


def _is_l12_wo_clause():
    from sqlalchemy import and_, or_, not_
    return and_(or_(WorkOrder.work_id.like("L1L2-%"), WorkOrder.stage.in_(["l1", "l2"])),
                not_(WorkOrder.work_id.like("L3L4-%")), not_(WorkOrder.work_id.like("STRS-%")))


def _is_l12_wo(wo) -> bool:
    wid = wo.work_id or ""
    return ((wid.startswith("L1L2-") or (wo.stage or "") in ("l1", "l2"))
            and not wid.startswith(("L3L4-", "STRS-")))


def _scrap_exists(*labels):
    """SQL: this WorkOrder row was closed by a scrap step (any of `labels`):
    an L3L4- WorkID with an "L3/L4 <type>" note, or an L1/L2 WorkID with a
    "Back to Inventory — <type>" note, within _SCRAP_WINDOW of its close."""
    from sqlalchemy import and_, exists, or_

    def _near(prefix):
        return exists().where(
            StageMovement.device_id == WorkOrder.device_id,
            or_(*[StageMovement.notes.like(prefix.format(lb) + "%") for lb in labels]),
            StageMovement.moved_at >= WorkOrder.completed_at - _SCRAP_WINDOW,
            StageMovement.moved_at <= WorkOrder.completed_at + _SCRAP_WINDOW,
        )
    return and_(
        WorkOrder.completed_at.isnot(None),
        or_(and_(WorkOrder.work_id.like("L3L4-%"), _near(_SCRAP_NOTE_L34)),
            and_(_is_l12_wo_clause(), _near(_SCRAP_NOTE_L12))),
    )


def _fmt(dt, f="%d-%m-%Y %H:%M"):
    return dt.strftime(f) if dt else ""


# Stage tiles / Stage & Staff Summary (2026-10-27): distinct tags grouped by
# the table's own Stage column (stage_value), so the tiles, the export
# summaries and a Stage filter all describe the same rows. Stages outside
# these groups are left out of the tiles; the summary sheets list them under
# "Other". (When the table is capped, the tiles fall back to each WorkID's own
# stage in SQL — see _sql_stage_tile_counts.)
PSIQC_CODE = "psiqc"                 # WorkOrder.stage of a Pre-Sale IQC WorkID
PSIQC_STAGE = "pre_sale_iqc"         # its Stage column value (not a DeviceStage)
PSIQC_LABEL = "Pre-Sale QC"   # was "Pre-Sale IQC" (renamed 2026-11-03)


async def _psiqc_tile_counts(db, w_range, visible_usernames=None) -> dict:
    """Pre-Sale IQC tile (2026-10-30), following the Work Date From/To:
    moved   = tags in the Pre-Sale IQC page's Assigned table that were moved
              there (PSQC WorkID created) in the range;
    started = PSQC WorkIDs whose Start was pressed in the range (cancelled
              starts drop out — Cancel clears started_at).
    No range = all time. visible_usernames (non-admin) limits Started to the
    viewer's team, like the table."""
    from routers.pre_sale_iqc import assigned_tag_count
    lo, hi = w_range if w_range else (None, None)
    q = select(func.count()).select_from(WorkOrder).where(
        WorkOrder.stage == PSIQC_CODE, WorkOrder.started_at.isnot(None),
        WorkOrder.status.in_(("in_progress", "completed")))
    if lo is not None:
        q = q.where(WorkOrder.started_at >= lo, WorkOrder.started_at <= hi)
    if visible_usernames is not None:
        q = q.where(WorkOrder.assigned_username.in_(visible_usernames))
    # Pass / Fail (2026-11-03): Mark Complete's result, saved on the
    # PRE_SALE_IQC_COMPLETED audit entry, for completions in the range — by
    # the person who completed it for a non-admin's team.
    import json as _json
    from models.engines import AuditLog
    aq = select(AuditLog.new_value, AuditLog.username).where(AuditLog.action == "PRE_SALE_IQC_COMPLETED")
    if lo is not None:
        aq = aq.where(AuditLog.timestamp >= lo, AuditLog.timestamp <= hi)
    if visible_usernames is not None:
        aq = aq.where(AuditLog.username.in_(visible_usernames))
    passed = failed = 0
    for nv, _u in (await db.execute(aq)).all():
        try:
            r = (_json.loads(nv or "{}") or {}).get("result")
        except (TypeError, ValueError):
            r = None
        if r == "fail":
            failed += 1
        else:
            # "pass", or no result: completed before Pass / Fail existed —
            # counted as Pass (2026-12-01, Pankaj).
            passed += 1
    return {"moved": await assigned_tag_count(db, lo, hi),
            "started": (await db.execute(q)).scalar() or 0,
            "pass": passed, "fail": failed,
            # Pending (2026-11-03): tags in the Pre-Sale QC page's Assigned
            # table right now — a live count, not the Work Date range.
            "pending": await assigned_tag_count(db)}

from services import system_colors as _sc   # noqa: E402 — tile colours follow System Colors (2026-12-13)
STAGE_GROUPS = [
    ("l1l2", "L1/L2", ("l1", "l2"), _sc.var("primary", "#0d6efd"), "bi-tools"),
    ("l3l4", "L3/L4", ("l3",), _sc.var("purple", "#6f42c1"), "bi-cpu"),
    ("stress", "Stress", ("qc_check",), _sc.var("orange", "#fd7e14"), "bi-speedometer2"),
    ("cosmetic", "Cosmetic", ("cosmetic_received", "cleaning", "putty", "dry_sanding", "masking",
                              "painting", "water_sanding", "cosmetic_completed"), _sc.var("teal", "#0aa2c0"), "bi-droplet"),
    ("final_qc", "Final QC", ("final_qc", "final_qc_pass_hold", "final_qc_fail_hold"), _sc.var("success", "#0F7A37"), "bi-patch-check"),
    # Pre-Sale QC card removed, Returned card added (2026-11-21, Pankaj) —
    # Returned is built from Return records (_returned_card), not WorkIDs.
]
RETURNED_GROUP = ("returned", "Returned", (), _sc.var("secondary", "#6c757d"), "bi-arrow-return-left")
_GROUP_BY_STAGE = {sv: key for key, _l, svs, _c, _i in STAGE_GROUPS for sv in svs}


def _wid_stage_value(work_id, code, code_stage) -> str:
    """Stage a WorkID was created for: the L3/L4 and Stress hand-off prefixes,
    else the stage code stored on the WorkID."""
    wid = work_id or ""
    if wid.startswith("L3L4-"):
        return "l3"
    if wid.startswith("STRS-"):
        return "qc_check"
    st = code_stage.get((code or "").strip())
    return st.value if st else ""


def _build_code_stage() -> dict:
    """WorkOrder.stage code -> DeviceStage (the stage stored ON a WorkID)."""
    from routers.cosmetic import MOVE_STAGE_CODE
    code_stage = {}
    for st in DeviceStage:
        code_stage.setdefault(st.value[:5], st)
    code_stage.update({code: st for st, code in MOVE_STAGE_CODE.items()})
    code_stage.update({"l1": DeviceStage.l1, "l2": DeviceStage.l2, "l3": DeviceStage.l3})
    # Stress Test WorkIDs (2026-10-27): "strs" (Stress Test page result,
    # routers/stress_api.py) and "qc" (STRS- hand-off / bucket assignment)
    # had no mapping, so they never matched Stress anywhere a WorkID's own
    # stage was read (stage tiles, SQL Stage filter).
    code_stage.update({"qc": DeviceStage.qc_check, "strs": DeviceStage.qc_check})
    return code_stage


# ── The table's Stage column, reproduced in SQL (2026-10-27) ────────────────
# The Stage column is worked out per row in Python (see the items loop in
# workid_status): a reassigned WorkID shows its own stage code, an L3L4- /
# STRS- hand-off shows L3 / Stress, and every other WorkID shows the From
# stage of the Asset History movement matched to it (nearest its completed_at,
# else the device's latest). The Stage filter used to run on that column only
# AFTER the MAIN_ROW_CAP cut, so a Stage-only view of a busy stage saw just the
# Stage rows among the 3,000 most recent WorkIDs, while the tiles counted all
# of them. The same three rules as SQL let the filter, the tiles and the export
# all work on every matching WorkID.
def _matched_from_stage_sq():
    """Correlated scalar subquery: From stage of the movement the page matches
    to this WorkOrder row (_movement_for_work_order), ignoring the L3/L4
    request movement (_is_l3l4_request_movement)."""
    from sqlalchemy import case, extract, or_
    nearest = func.abs(extract("epoch", StageMovement.moved_at - WorkOrder.completed_at))
    latest = -extract("epoch", StageMovement.moved_at)
    order = case((WorkOrder.completed_at.isnot(None), nearest), else_=latest)
    return (select(StageMovement.from_stage)
            .where(StageMovement.device_id == WorkOrder.device_id,
                   or_(StageMovement.notes.is_(None),
                       ~StageMovement.notes.like("Requested to L3/L4%")))
            .order_by(order.asc().nulls_last(), StageMovement.moved_at.asc())
            .limit(1)
            .correlate(WorkOrder)
            .scalar_subquery())


def _cosmetic_exit_sq(col):
    """Correlated scalar subquery (to_stage or moved_at) of the first move
    out of Cosmetic — to Final QC, or back to L1/L2 / L3/L4 — while this
    WorkOrder was the tag's WorkID (Cosmetic Pass / Fail, 2026-10-28)."""
    from sqlalchemy import text as _text
    start = func.coalesce(WorkOrder.assigned_at, WorkOrder.created_at)
    end = func.coalesce(WorkOrder.completed_at, func.now()) + _text("interval '10 minutes'")
    c = StageMovement.to_stage if col == "to_stage" else StageMovement.moved_at
    return (select(c)
            .where(StageMovement.device_id == WorkOrder.device_id,
                   StageMovement.from_stage.in_([DeviceStage(v) for v in _COSMETIC_VALUES]),
                   StageMovement.to_stage.in_([DeviceStage(v) for v in _COSMETIC_EXIT_TO]),
                   StageMovement.moved_at >= start, StageMovement.moved_at <= end)
            .order_by(StageMovement.moved_at.asc()).limit(1)
            .correlate(WorkOrder).scalar_subquery())


def _qc_next_stage_sq(from_value):
    """Correlated scalar subquery: To stage of the move out of `from_value`
    (qc_check = Stress Test, final_qc = Final QC) closest to this WorkOrder's
    completed_at, within 10 min — read by _qc_verdict (2026-10-28)."""
    from sqlalchemy import extract
    diff = func.abs(extract("epoch", StageMovement.moved_at - WorkOrder.completed_at))
    return (select(StageMovement.to_stage)
            .where(StageMovement.device_id == WorkOrder.device_id,
                   StageMovement.from_stage == DeviceStage(from_value),
                   StageMovement.to_stage != DeviceStage(from_value),
                   WorkOrder.completed_at.isnot(None), diff <= 600)
            .order_by(diff.asc()).limit(1)
            .correlate(WorkOrder).scalar_subquery())


def _is_reassigned_row():
    from sqlalchemy import and_
    return and_(WorkOrder.status == "reassigned", WorkOrder.completed_at.isnot(None))


def _displayed_stage_clause(stage_vals, code_stage):
    """SQL WHERE: the row's Stage column is one of stage_vals."""
    from sqlalchemy import and_, or_, not_, false, true
    vals = set(stage_vals)
    codes = [c for c, st in code_stage.items() if st.value in vals]
    codes += [v for v in vals if v not in code_stage]      # unmapped code shown as-is
    handoff = or_(WorkOrder.work_id.like("L3L4-%"), WorkOrder.work_id.like("STRS-%"))
    handoff_match = []
    if "l3" in vals:
        handoff_match.append(WorkOrder.work_id.like("L3L4-%"))
    if "qc_check" in vals:
        handoff_match.append(and_(WorkOrder.work_id.like("STRS-%"),
                                  not_(WorkOrder.work_id.like("L3L4-%"))))
    enum_vals = [st for st in DeviceStage if st.value in vals]
    not_reassigned = func.coalesce(not_(_is_reassigned_row()), True)
    # Reassigned and still-open rows show the stage stored on the WorkID
    # (open ones since 2026-10-28 — see the items loop).
    known = list(code_stage)
    own_stage_row = or_(_is_reassigned_row(),
                        and_(WorkOrder.status.notin_(["completed", "reassigned"]), WorkOrder.stage.in_(known)))
    not_reassigned = not_(own_stage_row)
    # Pre-Sale IQC WorkIDs (2026-10-29) always show their own stage.
    is_ps = WorkOrder.stage == PSIQC_CODE
    return or_(
        and_(is_ps, true()) if PSIQC_STAGE in vals else false(),
        and_(not_(is_ps), own_stage_row, WorkOrder.stage.in_(codes or ["__none__"])),
        and_(not_(is_ps), not_reassigned, or_(*handoff_match) if handoff_match else false()),
        and_(not_(is_ps), not_reassigned, not_(handoff),
             _matched_from_stage_sq().in_(enum_vals) if enum_vals else false()),
    )


def _displayed_stage_value(status, completed_at, work_id, code, from_stage, code_stage) -> str:
    """Python twin of _displayed_stage_clause for rows read back from SQL."""
    if (code or "").strip() == PSIQC_CODE:
        return PSIQC_STAGE                                  # Pre-Sale IQC: always its own stage
    if status == "reassigned" and completed_at:
        st = code_stage.get((code or "").strip())
        return st.value if st else (code or "")
    if status not in ("completed", "reassigned") and (code or "").strip() in code_stage:
        return code_stage[(code or "").strip()].value       # open: its own stage (2026-10-28)
    wid = work_id or ""
    if wid.startswith("L3L4-"):
        return "l3"
    if wid.startswith("STRS-"):
        return "qc_check"
    return getattr(from_stage, "value", from_stage) or ""


def _stage_group(stage_value) -> str:
    return _GROUP_BY_STAGE.get(stage_value or "", "other")


def _count_status(it) -> str:
    """Status the tiles / summaries count a row under. Same as the WorkID's
    status, except under a Work Date range a WorkID completed OUTSIDE the
    range (it is listed because a PNA part was marked in the range) counts as
    in progress — so Completed is exactly what was completed in the range
    (2026-10-28)."""
    return it.get("count_status") or it.get("wo_status") or ""


def _is_done(status) -> bool:
    return status == "completed"


def _is_open(status) -> bool:
    return status not in ("completed", "reassigned")


_STRESS_FAIL_TO = ("l1", "l2", "l3")
_FQC_PASS_TO = ("final_qc_pass_hold", "ready_to_sale")
_QC_GROUP_FROM = {"stress": "qc_check", "final_qc": "final_qc"}


def _qc_verdict(group, to_stage) -> str:
    """Stress: back to L1/L2 or L3/L4 = Fail, anything else (Cosmetic) = Pass.
    Final QC: to Pass Hold / Ready to Sale = Pass, anything else = Fail.
    Since 2026-12-03 there is no Pass / Fail Hold: a Pass moves Final QC ->
    Ready to Sale and a Fail moves straight to its routed stage, so the same
    rule counts old and new verdicts alike (Pass Hold kept for old rows)."""
    to = getattr(to_stage, "value", to_stage) or ""
    if group == "stress":
        return "fail" if to in _STRESS_FAIL_TO else "pass"
    if group == "final_qc":
        return "pass" if to in _FQC_PASS_TO else "fail"
    return ""


_COSMETIC_VALUES = ("cosmetic_received", "cleaning", "putty", "dry_sanding", "masking",
                    "painting", "water_sanding", "cosmetic_completed")
_COSMETIC_EXIT_TO = ("final_qc", "l1", "l2", "l3")
# The hands-on Cosmetic steps (Cosmetic card Pass = moved out of one of these
# to Cosmetic Completed / Final QC, 2026-12-01).
_COSMETIC_WORK_STAGES = [DeviceStage.cleaning, DeviceStage.putty, DeviceStage.dry_sanding,
                         DeviceStage.masking, DeviceStage.painting, DeviceStage.water_sanding]


async def _cosmetic_visits(db, device_ids) -> dict:
    """device_id -> the times it came INTO Cosmetic from another stage, oldest first."""
    cos = [DeviceStage(v) for v in _COSMETIC_VALUES]
    out: dict = {}
    ids = list(device_ids)
    for i in range(0, len(ids), 2000):
        for did, frm, at in (await db.execute(
                select(StageMovement.device_id, StageMovement.from_stage, StageMovement.moved_at)
                .where(StageMovement.device_id.in_(ids[i:i + 2000]), StageMovement.to_stage.in_(cos))
                .order_by(StageMovement.moved_at))).all():
            if at and frm not in cos:
                out.setdefault(did, []).append(at)
    return out


def _this_visit(entries, at, created, completed) -> bool:
    """Was a Cosmetic WorkID part of the visit that ended at `at`? (2026-12-26, Pankaj)
    One finished on an earlier visit is not: its engineer didn't work on the tag this
    time. 5 minutes' slack: the WorkID may be saved just before the move."""
    start = max((e for e in entries or () if e <= at), default=None)
    return start is None or created >= start - timedelta(minutes=5) or completed is None or completed >= start


def _cosmetic_result(wo, dev_movements, now):
    """(result, at) for a Cosmetic WorkID (2026-10-28): the tag LEFT Cosmetic
    while this WorkID was its WorkID — on to Final QC = "pass", back to L1/L2
    or L3/L4 = "fail". Moves inside Cosmetic (Paint Fail back to Painting,
    or any rework) are neither. ("", None) when the tag didn't leave."""
    start = wo.assigned_at or wo.created_at
    end = (wo.completed_at or now) + timedelta(minutes=10)
    for m in dev_movements:                      # oldest first
        if not m.moved_at or (start and m.moved_at < start) or m.moved_at > end:
            continue
        frm = getattr(m.from_stage, "value", m.from_stage)
        to = getattr(m.to_stage, "value", m.to_stage)
        if frm in _COSMETIC_VALUES and to in _COSMETIC_EXIT_TO:
            return ("pass" if to == "final_qc" else "fail"), m.moved_at
    return "", None


def _cosmetic_exit_owners(entries) -> set:
    """entries: (key, tag/device, exit_at, completed_at) of Cosmetic WorkIDs
    that saw an exit move. Returns the keys that own their exit: per (tag,
    exit) the WorkID completed nearest the exit (an open one only if none
    was completed), so one exit is one Pass / Fail."""
    best = {}
    for key, dev, exit_at, done_at in entries:
        d = abs((done_at - exit_at).total_seconds()) if done_at else 10 ** 9
        k = (dev, exit_at)
        if k not in best or d < best[k][0]:
            best[k] = (d, key)
    return {key for _d, key in best.values()}


def _qc_result(wo, dev_movements, group) -> str:
    """"pass" / "fail" for a completed Stress Test or Final QC WorkID
    (2026-10-28): where the tag went from that stage at the time the WorkID
    was closed (the move out within 10 minutes). "" if unknown."""
    src = _QC_GROUP_FROM.get(group)
    if not src or not wo.completed_at:
        return ""
    # Same-stage rows (Final QC -> Final QC "price finalized") aren't a move out.
    outs = [m for m in dev_movements
            if getattr(m.from_stage, "value", m.from_stage) == src and m.moved_at
            and getattr(m.to_stage, "value", m.to_stage) != src
            and abs((m.moved_at - wo.completed_at).total_seconds()) <= 600]
    if not outs:
        # No move out within 10 minutes (2026-11-21): the tag's first move out
        # of that stage after the WorkID closed. None yet = still there, the
        # card counts it as Started (the tag hasn't left with a result).
        later = [m for m in dev_movements
                 if getattr(m.from_stage, "value", m.from_stage) == src and m.moved_at
                 and getattr(m.to_stage, "value", m.to_stage) != src and m.moved_at >= wo.completed_at]
        if not later:
            return ""
        return _qc_verdict(group, min(later, key=lambda m: m.moved_at).to_stage)
    m = min(outs, key=lambda m: abs((m.moved_at - wo.completed_at).total_seconds()))
    return _qc_verdict(group, m.to_stage)


# Stage members per card (2026-11-21, Pankaj): users who can work the stage —
# same rule as the Change Engineer list (stock._CE_STAGE_ROLES / modules) —
# and marked attendance in the date range. Admins are not counted.
_PEOPLE_STAGE = {"l1l2": "l1", "l3l4": "l3", "stress": "qc_check",
                 "cosmetic": "cosmetic_received", "final_qc": "final_qc"}


async def _stage_members(db, d_lo, d_hi, entities=None, present_only: bool = True) -> dict:
    """{group: {username: name}} — each stage's members who marked attendance
    (not absent) in the range. One list for the cards' Team and the Team
    Productivity Stage / Staff Summary (2026-11-22, Pankaj). Built-in roles by
    stock._CE_STAGE_ROLES; a custom role by its Permission Matrix — explicitly
    enabled for that stage's pages. A role enabled for more than 2 stages is a
    manager / broad role, not a stage member, so it isn't counted. Returned:
    users whose Designation is "Return Engineer". Admins never count.

    entities (2026-12-01, Pankaj): only users sharing one of these Entities
    (primary or additional) — the logged-in user's; None = everyone.
    present_only=False: every active member, present or not (the card's Total)."""
    from models.attendance import Attendance
    from models.role_permissions import has_explicit_perm
    from routers.stock import _CE_STAGE_ROLES, _CE_STAGE_MODULES
    present = select(Attendance.user_id).where(Attendance.date >= d_lo, Attendance.date <= d_hi,
                                               func.coalesce(Attendance.status, "present") != "absent")
    uq = select(User.username, User.full_name, User.role, User.designation, User.entity, User.entities) \
        .where(User.status.isnot(False))
    if present_only:
        uq = uq.where(User.id.in_(present))
    want = {e.strip().lower() for e in (entities or []) if (e or "").strip()}
    users = []
    for un, fn, role, desig, ent, ents in (await db.execute(uq)).all():
        if want:
            mine = {(ent or "").strip().lower()} | {e.strip().lower() for e in (ents or "").split(",") if e.strip()}
            if not (mine & want):
                continue
        users.append((un, fn, role, desig))
    builtin = {r.value for r in UserRole}
    out = {g: {} for g, *_ in STAGE_GROUPS}
    out["returned"] = {}
    cache: dict = {}
    for un, fn, role, desig in users:
        rv = role.value if hasattr(role, "value") else str(role or "")
        if not rv or rv == "admin":
            continue
        if rv not in cache:
            groups = set()
            for g, sv in _PEOPLE_STAGE.items():
                if rv in _CE_STAGE_ROLES.get(sv, ()):
                    groups.add(g)
                elif rv not in builtin and any(has_explicit_perm(rv, m) for m in _CE_STAGE_MODULES.get(sv, ())):
                    groups.add(g)
            if rv not in builtin and has_explicit_perm(rv, "pre_sale_iqc"):
                groups.add("pre_sale_iqc")
            if rv not in builtin and len(groups) > 2:
                groups = set()
            cache[rv] = groups
        for g in cache[rv]:
            out.setdefault(g, {})[un] = (fn or "").strip() or un
        if (desig or "").strip().lower() == "return engineer":
            out["returned"][un] = (fn or "").strip() or un
    return out


def _user_entities(user) -> list:
    try:
        return list(getattr(user, "all_entities", None) or [])
    except Exception:
        return [user.entity] if getattr(user, "entity", None) else []


async def _stage_team(db, w_range, items, present_members, current_user) -> dict:
    """{group: (attendance, worked, total)} for the cards' title line."""
    ents = _user_entities(current_user)
    lo, hi = _day_range(w_range)
    roster = await _stage_members(db, lo.date(), hi.date(), entities=ents, present_only=False)
    ent_users = None
    if ents:
        want = {e.strip().lower() for e in ents if e}
        ent_users = set()
        for un, ent, extra in (await db.execute(select(User.username, User.entity, User.entities))).all():
            mine = {(ent or "").strip().lower()} | {e.strip().lower() for e in (extra or "").split(",") if e.strip()}
            if mine & want:
                ent_users.add(un)
    worked: dict = {}
    for it in items:
        un = it.get("engineer_username")
        if not un or it.get("waiting") or it.get("reassigned_at") or _count_status(it) == "reassigned":
            continue
        if ent_users is not None and un not in ent_users:
            continue
        sv = it.get("stage_value")
        g = "returned" if sv == "rma" else _stage_group(sv)
        worked.setdefault(g, set()).add(un)
    groups = [g for g, *_ in STAGE_GROUPS] + ["returned"]
    return {g: (len((present_members or {}).get(g) or {}), len(worked.get(g) or ()), len(roster.get(g) or {}))
            for g in groups}


async def _stage_people(db, d_lo, d_hi) -> dict:
    """{group: number of members present} — see _stage_members."""
    return {g: len(m) for g, m in (await _stage_members(db, d_lo, d_hi)).items()}


# Cards whose Completed line is their Pass | Fail (2026-11-21, Pankaj).
_RESULT_GROUPS = ("stress", "cosmetic", "final_qc", "pre_sale_iqc")


def _tag_day_keep(entries) -> set:
    """Tags, once per stage for the selected dates (2026-12-04, Pankaj; was
    once per day since 2026-11-21): of (key, group, tag, when, done) entries
    keep one per (group, tag) — its latest finished WorkID (completed or
    scrap), else its latest one. So a tag counts once on each card it went
    through, with its latest result there, and matches the Team Productivity
    Tag Summary; a tag that passed and is back waiting still counts its pass.
    The Staff Summary credits the same rows to the engineer of the final result
    (2026-12-11; it used to credit every visit)."""
    best = {}
    for k, g, t, w, done in entries:
        kk = (g, t)
        rank = (bool(done), w or datetime.min)
        if kk not in best or rank >= best[kk][1]:
            best[kk] = (k, rank)
    return {v[0] for v in best.values()}


def _day_range(w_range):
    """(start, end) of the Work Date range; today when there is none. The end
    is capped at now (a range running into the future means 'as of now')."""
    now = app_now()
    if w_range:
        lo, hi = w_range
        # A single date (only From, or only To filled in) means that one day.
        if hi.year >= 2999:
            hi = datetime(lo.year, lo.month, lo.day, 23, 59, 59)
        elif lo.year <= 1900:
            lo = datetime(hi.year, hi.month, hi.day)
    else:
        lo = datetime(now.year, now.month, now.day)
        hi = lo.replace(hour=23, minute=59, second=59)
    return lo, min(hi, now)


async def _stages_at(db, when, device_ids=None) -> dict:
    """{device_id: stage value} as of `when` — the current stage when `when` is
    now, else the last Asset History move on or before it. Trashed lots left out."""
    from models.lot import Lot as _Lot
    live = select(Device.id).outerjoin(_Lot, Device.lot_id == _Lot.id).where(_Lot.is_trashed.isnot(True))
    if when >= app_now() - timedelta(seconds=5):
        q = select(Device.id, Device.current_stage).where(Device.id.in_(live))
        if device_ids is not None:
            q = q.where(Device.id.in_(list(device_ids)))
    else:
        q = (select(StageMovement.device_id, StageMovement.to_stage)
             .where(StageMovement.moved_at <= when, StageMovement.device_id.in_(live))
             .distinct(StageMovement.device_id)
             .order_by(StageMovement.device_id, StageMovement.moved_at.desc()))
        if device_ids is not None:
            q = q.where(StageMovement.device_id.in_(list(device_ids)))
    return {d: _sv(st) for d, st in (await db.execute(q)).all()}


# Each card's Pending (2026-11-26, Pankaj) = tags sitting on that stage on the
# date, never counting trashed tags (tag or its lot), External Partner Test
# tags or inactive tags. Device flags are as of now.
#   L1/L2 = L1 (L2 is retired; its leftovers go via Data Fixes) · L3/L4 = L3
#   Stress = Stress Test · Cosmetic = Cosmetic Received .. Cosmetic Completed
#   Final QC = Final QC
_PAGE_PENDING_STAGES = {
    "l1l2": ("l1",), "l3l4": ("l3",), "stress": ("qc_check",),
    "cosmetic": _COSMETIC_VALUES, "final_qc": ("final_qc",),
}


async def _page_pending(db, when, device_ids=None) -> dict:
    """{group: Pending} — see _PAGE_PENDING_STAGES."""
    rows = await _page_pending_rows(db, when, device_ids)
    return {g: sum(1 for gg, _d, _v in rows if gg == g) for g in _PAGE_PENDING_STAGES}


async def _page_pending_rows(db, when, device_ids=None) -> list:
    """[(group, device_id, stage value)] — the tags behind each card's Pending
    (2026-12-01: also the export's "Pending on Stage" sheet, so the two always
    agree)."""
    from models.master import EXTERNAL_PARTNER_TEST_ENTITY
    st_at = await _stages_at(db, when, device_ids)      # trashed lots left out
    want = {v for vals in _PAGE_PENDING_STAGES.values() for v in vals}
    ids = [d for d, v in st_at.items() if v in want]
    ok = set()
    for c in _chunks(ids):
        for did, active, trashed, ent in (await db.execute(
                select(Device.id, Device.is_active, Device.is_trashed, Device.entity)
                .where(Device.id.in_(c)))).all():
            if active is not False and trashed is not True and ent != EXTERNAL_PARTNER_TEST_ENTITY:
                ok.add(did)
    return [(g, d, st_at[d]) for g, vals in _PAGE_PENDING_STAGES.items()
            for d in ids if d in ok and st_at[d] in vals]


async def _dark_tiles(db, w_range, stage_tiles, items) -> dict:
    """The four dark tiles (2026-11-22, Pankaj) — totals of the cards below:
      Total Pending  = Pending of every stage card — tags sitting on each
                       stage on the last date (not Returned: those tags are
                       already on the L1/L2, L3/L4 cards)
      Total PNA      = tags on the L1/L2 / L3/L4 cards holding a PNA part on
                       the last date
      Total Repaired = the Final QC card's Pass
      Total Scrap    = tags scrapped on the L1/L2 / L3/L4 cards, each tag once"""
    from sqlalchemy import and_, or_
    from models.pna_part import DevicePNAPart
    lo, hi = _day_range(w_range)
    card = lambda g, k: int((stage_tiles.get(g) or {}).get(k, 0) or 0)  # noqa: E731
    lx_ids = {it.get("device_id") for it in items
              if _stage_group(it.get("stage_value")) in ("l1l2", "l3l4")
              and _count_status(it) != "reassigned" and it.get("device_id")}
    pna = 0
    for c in _chunks(lx_ids):
        pna += len(set((await db.execute(
            select(DevicePNAPart.device_id).distinct()
            .where(DevicePNAPart.device_id.in_(c), DevicePNAPart.marked_at <= hi,
                   or_(and_(DevicePNAPart.cleared_at.is_(None), DevicePNAPart.is_active.is_(True)),
                       DevicePNAPart.cleared_at > hi)))).scalars().all()))
    _d = lambda x: x.strftime("%d-%b-%Y")  # noqa: E731
    span = _d(lo) if lo.date() == hi.date() else "%s to %s" % (_d(lo), _d(hi))
    return {"on": _d(hi), "span": span,
            # Each card's Pending is every tag sitting on that stage on the
            # last date (Started included), 2026-11-22.
            "pending": sum(card(g, "pending") for g, *_ in STAGE_GROUPS),
            "pna": pna,
            "repaired": card("final_qc", "pass"),
            # Scrap: tags on the L1/L2 / L3/L4 cards closed by a scrap decision,
            # each tag once even when both stages scrapped it (2026-11-22).
            "scrap": len({it.get("device_id") or it.get("barcode") for it in items
                          if it.get("scrap") and _count_status(it) != "reassigned"
                          and _stage_group(it.get("stage_value")) in ("l1l2", "l3l4")})}


async def _returned_card(db, w_range, items, want_ids: bool = False) -> dict:
    """Customer Return card (2026-11-27, Pankaj): counted from the RMA Devices
    page (/repair/rma), each tag once:
      Pending = tags on RMA Devices on the last date (replacement tags, Ready
                as they arrive, left out)
      Started = tags picked (Pick This) on RMA Devices in the range
      Pass    = tags made Ready (Return Stock: ready for dispatch) in the range
      Replace = replacement tags put on RMA Devices in the range — the ones
                with the "Replaced with <tag>" badge
      assigned (Moved) = tags moved to RMA Devices in the range."""
    lo, hi = _day_range(w_range)
    rma = DeviceStage.rma
    moves = (await db.execute(
        select(StageMovement.device_id, StageMovement.from_stage, StageMovement.to_stage,
               StageMovement.moved_at, StageMovement.notes)
        .where(or_(StageMovement.to_stage == rma, StageMovement.from_stage == rma),
               StageMovement.moved_at <= hi)
        .order_by(StageMovement.moved_at))).all()
    last, arrival, moved, ready, repl = {}, {}, set(), set(), set()
    for did, fr, to, at, notes in moves:
        last[did] = to
        if to == rma and fr != rma:
            arrival[did] = (notes or "").startswith("RMA Replace")
        if at < lo:
            continue
        if to == rma and fr != rma:
            (repl if arrival[did] else moved).add(did)
        elif fr == rma and to not in (rma, DeviceStage.iqc) and not arrival.get(did):
            ready.add(did)      # Ready (a replacement tag leaving at dispatch is a Replace, not a Pass)
    pending = {did for did, to in last.items() if to == rma and not arrival.get(did)}
    if pending:
        live = set()
        for c in _chunks(pending):
            live.update((await db.execute(
                select(Device.id).outerjoin(Lot, Device.lot_id == Lot.id)
                .where(Device.id.in_(c), *live_tag_filters()))).scalars().all())
        pending &= live
    started = set((await db.execute(
        select(WorkOrder.device_id).distinct()
        .where(or_(WorkOrder.stage == "rma", WorkOrder.work_id.like("RMA-%")),
               WorkOrder.assigned_user_id.isnot(None),
               WorkOrder.assigned_at >= lo, WorkOrder.assigned_at <= hi))).scalars().all())
    out = {"assigned": len(moved), "pending": len(pending), "started": len(started),
           "pass": len(ready), "replace": len(repl)}
    if want_ids:            # the export's "Pending on Stage" sheet (2026-12-01)
        out["_pending_ids"] = pending
    return out


def _stage_tile_counts_from_items(items) -> dict:
    """{group: {"assigned", "pending", "started", "completed", "scrap", ...}}
    in WorkIDs, grouped by the table's own Stage column (stage_value).

    2026-11-20 (Pankaj): every card adds up —
      assigned (shown as "Moved") = pending + started + completed + scrap
      pending   = moved to the stage, not picked up yet (WorkID pending)
      started   = picked up, work going on (in progress)
      completed = done (scrap decisions apart)
    Reassigned WorkIDs count nowhere (they are listed only with Show
    Reassigned). Cosmetic is re-counted per visit (_cosmetic_as_tags and the
    Work Date move counts)."""
    counts = {key: {"assigned": 0, "pending": 0, "started": 0, "completed": 0, "scrap": 0,
                    "waiting": 0, "pass": 0, "fail": 0}
              for key, *_ in STAGE_GROUPS}
    cos_tags: dict = {}      # Cosmetic: tag -> [has open, has done]
    # A tag once per card for the dates (2026-12-04; was once per day).
    keep = _tag_day_keep((i, _stage_group(it.get("stage_value")), it.get("device_id") or it.get("barcode"),
                          it.get("moved_at"), _is_done(_count_status(it)) or bool(it.get("scrap")))
                         for i, it in enumerate(items) if _count_status(it) != "reassigned")
    for i, it in enumerate(items):
        if i not in keep:
            continue
        grp = _stage_group(it.get("stage_value"))
        g = counts.get(grp)
        if g is None:
            continue
        _cs = _count_status(it)
        if _cs == "reassigned":
            continue
        if grp == "cosmetic":
            t = cos_tags.setdefault(it.get("barcode"), [False, False])
            if _is_done(_cs):
                t[1] = True
            else:
                t[0] = True
        g["assigned"] += 1
        if it.get("waiting"):
            g["waiting"] += 1
        _res = it.get("qc_result")
        # "counted" (2026-12-04): work_id -> pass / fail for each WorkID this
        # card counts, so the Team Productivity export adds up to the card.
        _cnt = g.setdefault("counted", {})
        if it.get("scrap"):
            g["scrap"] += 1                 # scrap decision: counted apart from Completed
            _cnt[it.get("work_id")] = "fail"
        elif grp in _RESULT_GROUPS and grp != "cosmetic":
            # Stress / Final QC / Pre-Sale QC (2026-11-21): Completed IS Pass +
            # Fail; a completed WorkID without a result yet (the tag hasn't
            # left the stage) counts as Started.
            if _is_done(_cs) and _res in ("pass", "fail"):
                g["completed"] += 1
                g[_res] += 1
                _cnt[it.get("work_id")] = _res
            elif _is_done(_cs) or _cs == "in_progress":
                g["started"] += 1
            else:
                g["pending"] += 1
        elif _is_done(_cs):
            g["completed"] += 1
            _cnt[it.get("work_id")] = "pass"
        elif _cs == "in_progress":
            g["started"] += 1
        else:
            g["pending"] += 1
        if grp == "cosmetic" and _res in ("pass", "fail"):
            g[_res] += 1
    _cosmetic_as_tags(counts, cos_tags)
    return counts


def _cosmetic_as_tags(counts, cos_tags):
    """Cosmetic per laptop visit, not per WorkID (2026-11-02; 2026-11-20 lines):
    every Cosmetic sub-step (Cleaning, Putty, Painting, Water Sanding...)
    opens its own WorkID, so one laptop would add 4+. Moved = laptops with a
    Cosmetic WorkID in this view; Started = those with one still open;
    Completed = those with none open; Pending = the rest (0 here — with a
    Work Date range Moved / Completed / Pending come from the moves)."""
    if "cosmetic" in counts:
        c = counts["cosmetic"]
        # Completed = Pass + Fail (left Cosmetic); the rest still in it = Started
        # (2026-11-21). With a Work Date range the moves recount all lines.
        c["completed"] = c.get("pass", 0) + c.get("fail", 0)
        c["started"] = max(0, len(cos_tags) - c["completed"])
        c["pending"] = 0
        c["assigned"] = c["started"] + c["completed"]
        c["scrap"] = 0


def _rows_json(items) -> str:
    """The table's rows as compact JSON for the page's DataTable (2026-10-15).

    The table used to be rendered as up to MAIN_ROW_CAP <tr>s of HTML (each
    with its PNA history), which the browser then had to parse and DataTables
    had to read cell by cell before showing page 1. Shipping the rows as data
    with deferRender means only the visible page's rows are ever built.
    Keys are short on purpose: this is up to 3000 rows. Sort keys (as/cs)
    make the date columns sort by real date, not dd-mm-yyyy text."""
    import json
    rows = []
    for it in items:
        a, c = it.get("assigned_date"), it.get("completed_at")
        pna_tip = ""
        if it.get("pna"):
            pna_tip = "Parts: " + ", ".join(it.get("pna_parts") or [])
            if it.get("pna_marked_by"):
                pna_tip += f", Marked by: {it['pna_marked_by']}"
            if it.get("pna_marked_at"):
                pna_tip += f", at: {it['pna_marked_at']}"
        rows.append({
            "k": it["row_key"], "w": it["work_id"], "b": it.get("barcode") or "—",
            "m": it.get("model") or "—", "s": it.get("stage_label") or "—",
            "a": _fmt(a), "ad": _fmt(a, "%d-%m-%Y"), "as": _fmt(a, "%Y%m%d%H%M"),
            # Movement Date (2026-10-27): when the WorkID was opened — the
            # tag's arrival / hand-over. Assigned Date moves to the pick time.
            "mv": _fmt(it.get("moved_at")), "ms": _fmt(it.get("moved_at"), "%Y%m%d%H%M"),
            "wt": bool(it.get("waiting")),
            "c": _fmt(c), "cd": _fmt(c, "%d-%m-%Y"), "cs": _fmt(c, "%Y%m%d%H%M"),
            "d": it.get("days"), "n": it.get("notes") or "", "e": it.get("engineer") or "",
            "p": bool(it.get("pna")), "pt": pna_tip, "h": it.get("pna_history") or [],
            "r": _fmt(it.get("reassigned_at")), "rd": _fmt(it.get("reassigned_at"), "%d-%m-%Y"),
            "rt": it.get("reassigned_to") or "",
            "x": it.get("scrap") or "",
            # Tile filters (2026-10-24): status for Assigned / Ongoing /
            # Completed, and whether the tag's customer return falls in the Work Date range.
            "st": _count_status(it), "cr": bool(it.get("cust_return")),
            # Moved date / time: cards count a tag once per day (2026-11-21).
            "md": _fmt(it.get("moved_at"), "%Y-%m-%d"), "mt": _fmt(it.get("moved_at"), "%Y%m%d%H%M%S"),
            "sv": it.get("stage_value") or "", "sr": it.get("qc_result") or "",
        })
    # "</" escaped so a value can never close the <script> block it sits in.
    return json.dumps(rows, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


def _sql_filtered(full_stmt, stage_vals, cf, ct, exclude_admin, code_stage):
    """full_stmt as (id, bc, did) rows with the Python-side filters re-applied
    in SQL — exact Completed From/To (completed WorkIDs only), Exclude Admin.
    The Stage filter is already part of full_stmt (_displayed_stage_clause,
    applied before the row cap). Same rules as _sql_tile_counts."""
    q = full_stmt.with_only_columns(
        WorkOrder.id.label("id"), WorkOrder.barcode.label("bc"), WorkOrder.device_id.label("did"),
    ).order_by(None)
    if cf or ct:
        q = q.where(WorkOrder.status == "completed")
        if cf:
            q = q.where(WorkOrder.completed_at >= cf)
        if ct:
            q = q.where(WorkOrder.completed_at <= ct.replace(hour=23, minute=59, second=59))
    if exclude_admin:
        admins = select(User.username).where(User.role == UserRole.admin)
        q = q.where(WorkOrder.assigned_username.notin_(admins))
    return q


async def _sql_tile_counts(db, full_stmt, *, stage_vals, cf, ct, exclude_admin, code_stage,
                           w_range=None) -> dict:
    """WorkID Status tiles counted in SQL over every WorkID matching the page's
    SQL filters (no row cap), with the Python-side filters re-applied as SQL:
    Stage (via the stage code stored on the WorkID), exact Completed From/To
    (completed WorkIDs only), Exclude Admin. Same definitions as the in-Python
    tiles, including the L1/L2 "Repair Started" = ongoing rule."""
    from sqlalchemy import and_, case, exists
    from models.pna_part import DevicePNAPart
    q = full_stmt.with_only_columns(
        WorkOrder.id.label("id"), WorkOrder.status.label("st"), WorkOrder.stage.label("sg"),
        WorkOrder.barcode.label("bc"), WorkOrder.device_id.label("did"),
        Device.l1l2_status.label("l12"),
        _scrap_exists(*SCRAP_TYPES.values()).label("scr"),
        WorkOrder.assigned_user_id.label("au"),
        WorkOrder.assigned_username.label("an"),
        WorkOrder.completed_at.label("ca"),
    ).order_by(None)
    # Stage: already in full_stmt (applied before the row cap).
    if cf or ct:
        q = q.where(WorkOrder.status == "completed")
        if cf:
            q = q.where(WorkOrder.completed_at >= cf)
        if ct:
            q = q.where(WorkOrder.completed_at <= ct.replace(hour=23, minute=59, second=59))
    if exclude_admin:
        admins = select(User.username).where(User.role == UserRole.admin)
        q = q.where(WorkOrder.assigned_username.notin_(admins))
    sub = q.subquery()
    eff = case((and_(sub.c.st == "pending", sub.c.sg.in_(["l1", "l2"]),
                     sub.c.l12 == "Repair Started"), "in_progress"), else_=sub.c.st)
    if w_range:
        # Work Date: a WorkID completed outside the range counts as in progress
        lo, hi = w_range
        eff = case((and_(sub.c.st == "completed",
                         ~func.coalesce(and_(sub.c.ca >= lo, sub.c.ca <= hi), False)), "in_progress"),
                   else_=eff)
    has_pna = exists().where(DevicePNAPart.device_id == sub.c.did, DevicePNAPart.is_active == True)  # noqa: E712
    # WorkIDs, not distinct tags (2026-10-28, Pankaj): the tiles count the
    # table's rows. Ongoing = every open WorkID (not started, started, or
    # waiting on a PNA part) — it was "in_progress" only, so Assigned never
    # equalled Completed + Ongoing + Scrap.
    # Assigned / Completed / Ongoing tiles count distinct TAGS (2026-10-30,
    # Pankaj; were WorkIDs) — the table still lists WorkIDs.
    from sqlalchemy import distinct
    _tags = func.count(distinct(sub.c.bc))
    r = (await db.execute(select(
        func.count().filter(eff.notin_(["completed", "reassigned"])),
        func.count().filter(eff.in_(["completed", "reassigned"])),
        func.count().filter(sub.c.st == "reassigned"),
        func.count().filter(eff == "pending"),
        _tags.filter(eff.notin_(["completed", "reassigned"])),
        _tags.filter(and_(eff == "completed", ~func.coalesce(sub.c.scr, False))),
        func.count().filter(and_(has_pna, eff.notin_(["completed", "reassigned"]))),
        _tags,
        func.count().filter(and_(sub.c.st.notin_(["completed", "reassigned"]),
                                 sub.c.au.is_(None),
                                 func.coalesce(func.trim(sub.c.an), "") == "")),
    ))).one()
    return {"open_workids": r[0], "closed_workids": r[1], "reassigned_workids": r[2],
            "open_tags": r[3], "ongoing_tags": r[4], "completed_tags": r[5], "total_pna": r[6],
            "assigned_tags": r[7], "waiting_tags": r[8]}


def _mv_from_stage_py(dev, completed_at):
    """Python twin of _matched_from_stage_sq: From stage of the movement
    nearest completed_at (ties: the earlier one), else the latest; L3/L4
    request rows ignored. `dev` = _dev_moves(...) for the tag."""
    times, mvs, undated = dev
    if not times:
        return undated[0].from_stage if undated else None
    if completed_at is None:
        return mvs[-1].from_stage
    i = bisect_left(times, completed_at)
    if i == 0:
        return mvs[0].from_stage
    if i == len(times):
        return mvs[-1].from_stage
    before, after = completed_at - times[i - 1], times[i] - completed_at
    return (mvs[i - 1] if before <= after else mvs[i]).from_stage


def _dev_moves(mvs):
    """(sorted moved_at list, matching movements, undated movements) of one
    tag's movements, without the L3/L4 request rows — for _mv_from_stage_py."""
    dated = [m for m in mvs if m.moved_at is not None
             and not (m.notes and m.notes.startswith("Requested to L3/L4"))]
    dated.sort(key=lambda m: m.moved_at)
    undated = [m for m in mvs if m.moved_at is None
               and not (m.notes and m.notes.startswith("Requested to L3/L4"))]
    return [m.moved_at for m in dated], dated, undated


def _qc_next_stage_py(mvs, completed_at, from_value):
    """Python twin of _qc_next_stage_sq."""
    if completed_at is None:
        return None
    best, best_d = None, None
    for m in mvs:
        if m.moved_at is None or _sv(m.from_stage) != from_value or _sv(m.to_stage) == from_value:
            continue
        d = abs((m.moved_at - completed_at).total_seconds())
        if d <= 600 and (best_d is None or d < best_d):
            best, best_d = m, d
    if best is None:            # first move out after it closed (2026-11-21)
        later = [m for m in mvs if m.moved_at is not None and m.moved_at >= completed_at
                 and _sv(m.from_stage) == from_value and _sv(m.to_stage) != from_value]
        best = min(later, key=lambda m: m.moved_at) if later else None
    return best.to_stage if best is not None else None


def _sv(stage):
    return getattr(stage, "value", stage)


async def _sql_stage_tile_counts(db, full_stmt, *, stage_vals, cf, ct, exclude_admin, code_stage,
                                 w_range=None) -> dict:
    """Stage tiles over EVERY matching WorkID when the table is capped (more
    than MAIN_ROW_CAP rows), grouped by the table's own Stage column.

    Speed (2026-10-28): the WorkIDs come from SQL, but the per-WorkID Asset
    History look-ups (matched From stage, Stress / Final QC next stage,
    Cosmetic exit) run in Python over one load of the movements — the same
    rules as _matched_from_stage_sq / _qc_next_stage_sq / _cosmetic_exit_sq.
    As six correlated subqueries per WorkID they took ~45 s of a ~50 s page
    over every WorkID."""
    q = _sql_filtered(full_stmt, stage_vals, cf, ct, exclude_admin, code_stage).with_only_columns(
        WorkOrder.stage.label("sg"), WorkOrder.status.label("st"), WorkOrder.work_id.label("wid"),
        WorkOrder.barcode.label("bc"), WorkOrder.completed_at.label("ca"),
        _scrap_exists(*SCRAP_TYPES.values()).label("scr"),
        WorkOrder.assigned_user_id.label("au"),
        WorkOrder.assigned_username.label("an"),
        WorkOrder.device_id.label("did"),
        func.coalesce(WorkOrder.assigned_at, WorkOrder.created_at).label("start"),
    )
    sub = q.subquery()
    rows = (await db.execute(
        select(sub.c.sg, sub.c.st, sub.c.wid, sub.c.bc, sub.c.ca, sub.c.scr, sub.c.au, sub.c.an,
               sub.c.did, sub.c.start)
    )).all()
    mv_by_dev = {}
    dev_ids = select(sub.c.did).distinct().scalar_subquery()
    for m in (await db.execute(
        select(StageMovement.device_id, StageMovement.from_stage, StageMovement.to_stage,
               StageMovement.moved_at, StageMovement.notes)
        .where(StageMovement.device_id.in_(dev_ids))
        .order_by(StageMovement.moved_at.asc())
    )).all():
        mv_by_dev.setdefault(m.device_id, []).append(m)

    now = app_now()
    exit_end = timedelta(minutes=10)
    # WorkIDs, not distinct tags (2026-10-28) — same as _stage_tile_counts_from_items.
    counts = {key: {"assigned": 0, "pending": 0, "started": 0, "completed": 0, "scrap": 0,
                    "waiting": 0, "pass": 0, "fail": 0}
              for key, *_ in STAGE_GROUPS}
    enriched = []
    starts = []
    dev_cache = {}
    for code, st, wid, bc, ca, scr, au, an, did, start in rows:
        mvs = mv_by_dev.get(did, ())
        # The From stage is only read when the row's Stage comes from it.
        fs = None
        if not (st == "reassigned" and ca) and not (
                st not in ("completed", "reassigned") and (code or "").strip() in code_stage) and not (
                (wid or "").startswith(("L3L4-", "STRS-"))) and (code or "").strip() != PSIQC_CODE:
            dm = dev_cache.get(did)
            if dm is None:
                dm = dev_cache[did] = _dev_moves(mvs)
            fs = _mv_from_stage_py(dm, ca)
        grp = _stage_group(_displayed_stage_value(st, ca is not None, wid, code, fs, code_stage))
        cx = cx_at = None
        if grp == "cosmetic":
            end = (ca or now) + exit_end
            for m in mvs:                           # oldest first: the first exit
                if (m.moved_at and (start is None or m.moved_at >= start) and m.moved_at <= end
                        and _sv(m.from_stage) in _COSMETIC_VALUES and _sv(m.to_stage) in _COSMETIC_EXIT_TO):
                    cx, cx_at = m.to_stage, m.moved_at
                    break
        enriched.append((code, st, wid, bc, ca, scr, au, an, mvs, grp, cx, cx_at))
        starts.append((did or bc, start))
    # A tag once per card for the dates (2026-12-04; was once per day).
    day_keep = _tag_day_keep((i, r[9], starts[i][0], starts[i][1],
                              (bool(r[5]) or _is_done(r[1])) and not (w_range and r[4] and not (
                                  w_range[0] <= r[4] <= w_range[1])))
                             for i, r in enumerate(enriched) if r[1] != "reassigned")
    keep = _cosmetic_exit_owners((i, r[3], r[11], r[4]) for i, r in enumerate(enriched)
                                 if r[9] == "cosmetic" and r[10] is not None and r[11] is not None)
    cos_tags: dict = {}
    for i, (code, st, wid, bc, ca, scr, au, an, mvs, grp, cx, cx_at) in enumerate(enriched):
        g = counts.get(grp)
        if g is None or st == "reassigned" or i not in day_keep:     # reassigned: counted nowhere (2026-11-20)
            continue
        _done_in = _is_done(st) and not (w_range and ca and not (w_range[0] <= ca <= w_range[1]))
        if scr and w_range and ca and not (w_range[0] <= ca <= w_range[1]):
            scr = None                      # scrap decided outside the range = still open then (2026-12-07)
        if grp == "cosmetic":
            t = cos_tags.setdefault(bc, [False, False])
            if _done_in:
                t[1] = True
            else:
                t[0] = True
        g["assigned"] += 1
        _cnt = g.setdefault("counted", {})     # work_id -> pass / fail (2026-12-04)
        if au is None and not (an or "").strip() and st not in ("completed", "reassigned"):
            g["waiting"] += 1
        if scr:
            g["scrap"] += 1                 # scrap decision: counted apart from Completed
            _cnt[wid] = "fail"
        elif not _done_in:
            # completed outside the Work Date range counts as in progress
            g["started" if st in ("in_progress", "completed") else "pending"] += 1
        elif grp in ("stress", "final_qc"):
            # Completed = Pass + Fail; no result yet = Started (2026-11-21)
            nxt = _qc_next_stage_py(mvs, ca, _QC_GROUP_FROM[grp])
            if nxt is not None:
                g["completed"] += 1
                g[_qc_verdict(grp, nxt)] += 1
                _cnt[wid] = _qc_verdict(grp, nxt)
            else:
                g["started"] += 1
        else:
            g["completed"] += 1
            _cnt[wid] = "pass"
        if cx is not None and grp == "cosmetic" and i in keep and not (
                w_range and not (cx_at and w_range[0] <= cx_at <= w_range[1])):
            g["pass" if _sv(cx) == "final_qc" else "fail"] += 1
    _cosmetic_as_tags(counts, cos_tags)
    return counts


async def _ready_pass_map(db, current_user, *, work_from="", work_to="", workid="", tag="",
                          engineer="") -> dict:
    """Tags moved INTO Ready for Sale from production between work_from ..
    work_to (2026-10-29): {device_id: (latest move, times, moved-from label)}.
    Any production stage counts (Final QC / Pass Hold, and cosmetic stages,
    L1, QC Check … bulk-moved straight there — chosen by Pankaj, it matches
    the offline record); NOT counted: Stock In (stock uploads), Ready ->
    Ready re-moves and returns from Sold. Counted by the movement, so a tag
    sold or returned afterwards still counts. WorkID / Tag / Engineer search
    and a non-admin's row visibility narrow it to tags with such a WorkID —
    the same rules as the table. Used by the Final QC tile's
    "(Ready for Sale - N)" and the Repair Summary export, so they agree."""
    wf, wt = _parse_date(work_from), _parse_date(work_to)
    # A single Work Date (only From or only To) means that one day (2026-11-22).
    wf, wt = (wf or wt), (wt or wf)
    q = (select(StageMovement.device_id, StageMovement.moved_at, StageMovement.from_stage)
         .where(StageMovement.to_stage == DeviceStage.ready_to_sale,
                StageMovement.from_stage.isnot(None),
                StageMovement.from_stage.notin_([DeviceStage.stock_in, DeviceStage.ready_to_sale,
                                                 DeviceStage.sold])))
    if wf:
        q = q.where(StageMovement.moved_at >= wf)
    if wt:
        q = q.where(StageMovement.moved_at <= wt.replace(hour=23, minute=59, second=59))
    is_admin = current_user.role.value == "admin"
    if not is_admin or workid or tag or engineer:
        wo = select(WorkOrder.device_id).where(WorkOrder.stage != "asgn", WorkOrder.status != "reassigned")
        if workid:
            wo = wo.where(WorkOrder.work_id.ilike(f"%{workid.strip()}%"))
        if tag:
            wo = wo.where(WorkOrder.barcode.ilike(f"%{tag.strip()}%"))
        if engineer:
            wo = wo.where(WorkOrder.assigned_username == engineer)
        if not is_admin:
            team = await managed_usernames(db, current_user.username)
            wo = wo.where(WorkOrder.assigned_username.in_(set(team) | {current_user.username}))
        q = q.where(StageMovement.device_id.in_(wo))
    out = {}
    for did, at, frm in (await db.execute(q)).all():
        last, n, lbl = out.get(did, (None, 0, ""))
        if last is None or (at and at > last):
            last, lbl = at, STAGE_LABELS.get(frm, getattr(frm, "value", frm) or "")
        out[did] = (last, n + 1, lbl)
    return out


@router.get("/workid-status", response_class=HTMLResponse)
async def workid_status(request: Request, db: AsyncSession = Depends(get_db),
                        current_user: User = Depends(get_current_user),
                        workid: str = Query(default=""),
                        tag: str = Query(default=""),
                        engineer: str = Query(default=""),
                        completed_from: str = Query(default=""),
                        completed_to: str = Query(default=""),
                        work_from: str = Query(default=""),
                        work_to: str = Query(default=""),
                        cosmetic_stage: str = Query(default=""),
                        exclude_admin: str = Query(default=""),
                        show_reassigned: str = Query(default=""),
                        scrap_type: str = Query(default="all"),
                        highlight: str = Query(default="")):
    # Default to today (2026-10-28, Pankaj — page load): opening the page with
    # no Work Date in the address shows today's work. Every WorkID ever made
    # took ~30 s to count; a day takes ~2 s. Clearing both dates and pressing
    # Search sends them empty, which still means "all dates". Links to one
    # WorkID / tag (?highlight=, ?workid=, ?tag=) or an old Completed range
    # are left as they are.
    qp = request.query_params
    if not any(k in qp for k in ("work_from", "work_to", "completed_from", "completed_to",
                                 "workid", "tag", "highlight")):
        work_from = work_to = app_now().date().isoformat()
    # Exclude Admin ticked by default (2026-11-22, Pankaj): no exclude_admin in
    # the address = ticked; the form sends "0" when it is unticked.
    if "exclude_admin" not in qp:
        exclude_admin = "1"
    elif exclude_admin.strip() in ("0", ""):
        exclude_admin = ""
    # "Show Reassigned" checkbox removed (2026-11-22): reassigned WorkIDs stay
    # out of the table (a ?highlight= link to one still finds it).
    show_reassigned = ""
    return await _workid_status_page(
        request=request, db=db, current_user=current_user, workid=workid, tag=tag,
        engineer=engineer, completed_from=completed_from, completed_to=completed_to,
        work_from=work_from, work_to=work_to,
        cosmetic_stage=cosmetic_stage, exclude_admin=exclude_admin,
        show_reassigned=show_reassigned, scrap_type=scrap_type, highlight=highlight,
        row_cap=MAIN_ROW_CAP)


async def _workid_status_page(*, request, db, current_user, workid="", tag="", engineer="",
                              completed_from="", completed_to="", work_from="", work_to="",
                              cosmetic_stage="",
                              exclude_admin="", show_reassigned="", scrap_type="all",
                              highlight="", row_cap=MAIN_ROW_CAP):
    """The page's data. row_cap=None loads every matching WorkID (Export,
    2026-10-27 — the workbook covers all matching rows, not just the 3,000
    the page table loads)."""
    # ── Base query: WorkOrders joined to their Device ──────────────────────────
    # stage="asgn" WorkOrders come from /transfers' "Assign To Employee" field
    # (routers/transfers.py) — plain assignment bookkeeping, not a repair/
    # cosmetic pipeline stage, so they have no Stage/StageMovement here to
    # show and only clutter this page. Left in place (not deleted) so All
    # Inventory's Employee filter/column and Device Detail's Work ID History,
    # which both join WorkOrder directly, keep working.
    stmt = (select(WorkOrder, Device)
            .join(Device, WorkOrder.device_id == Device.id, isouter=True)
            .where(WorkOrder.stage != "asgn")
            .order_by(WorkOrder.assigned_at.desc()))
    # "Show Reassigned" (2026-10-23, off by default): WorkIDs taken off an
    # engineer by Pick This / Change Engineer / a stage move are hidden from the
    # table, tiles and Export unless ticked. Filtered here, before the row cap.
    # A link to one WorkID (?highlight=) always finds it, reassigned or not.
    if not show_reassigned and not highlight:
        stmt = stmt.where(WorkOrder.status != "reassigned")
    # Scrap Type filter (default "All Scrap Types" since 2026-10-28; was
    # "No Scrap"): in SQL before the row cap, so the tiles and Export follow
    # it too. ?highlight= always finds its WorkID.
    scrap_type = (scrap_type or "all").strip().lower()
    if scrap_type not in ("all", "none", *SCRAP_TYPES):
        scrap_type = "all"
    scrap_clause = None
    if not highlight and scrap_type != "all":
        from sqlalchemy import not_
        if scrap_type == "none":
            scrap_clause = not_(_scrap_exists(*SCRAP_TYPES.values()))
        else:
            scrap_clause = _scrap_exists(SCRAP_TYPES[scrap_type])
    if workid:
        stmt = stmt.where(WorkOrder.work_id.ilike(f"%{workid.strip()}%"))
    if tag:
        stmt = stmt.where(WorkOrder.barcode.ilike(f"%{tag.strip()}%"))
    if engineer:
        stmt = stmt.where(WorkOrder.assigned_username == engineer)
    # Completed Date and Stage are both applied AFTER items are built below,
    # not here — the displayed Completed Date column and Stage column are
    # sourced from Asset History (the device's latest StageMovement), not
    # from WorkOrder.completed_at / Device.current_stage, so filtering
    # against those columns here filtered against a value the page no longer
    # showed (the reported "Completed Date filter not applying" bug).
    cf = _parse_date(completed_from)
    ct = _parse_date(completed_to)
    # The Completed From/To window also goes into the SQL BEFORE the row cap
    # below (2026-10-07: a WorkID completed on 6 Oct was "missing" because the
    # cap keeps only the MAIN_ROW_CAP most recently ASSIGNED WorkIDs, and the
    # date filter further down only ever saw those). WorkOrder.completed_at is
    # within seconds of the Completed Date shown (the matched movement), so the
    # SQL window is widened a little and the exact filter below still decides.
    if cf:
        stmt = stmt.where(WorkOrder.completed_at >= cf - timedelta(days=1))
    if ct:
        stmt = stmt.where(WorkOrder.completed_at <= ct.replace(hour=23, minute=59, second=59) + timedelta(days=2))

    # Work Date From/To (2026-10-28): a day's work = WorkIDs COMPLETED in the
    # range, plus WorkIDs on which their engineer marked a PNA part in the
    # range while the WorkID was open (assigned .. completed) — so an engineer's "worked on"
    # tags include the ones still waiting for parts. In SQL before the row
    # cap, so the table, tiles and Export all follow it.
    wf, wt = _parse_date(work_from), _parse_date(work_to)
    # A single Work Date (only From or only To) means that one day (2026-11-22).
    wf, wt = (wf or wt), (wt or wf)
    if wf or wt:
        from sqlalchemy import and_, exists, or_
        from models.pna_part import DevicePNAPart
        w_end = wt.replace(hour=23, minute=59, second=59) if wt else None
        done_in = [WorkOrder.status == "completed", WorkOrder.completed_at.isnot(None)]
        pna_in = [DevicePNAPart.device_id == WorkOrder.device_id,
                  DevicePNAPart.marked_by == WorkOrder.assigned_username,   # marked by that WorkID's engineer
                  DevicePNAPart.marked_at >= func.coalesce(WorkOrder.assigned_at, WorkOrder.created_at)
                  - timedelta(minutes=1),
                  or_(WorkOrder.completed_at.is_(None),
                      DevicePNAPart.marked_at <= WorkOrder.completed_at + timedelta(minutes=1))]
        # Opened (moved to the stage) in the range too (2026-11-20, Pankaj): the
        # cards count Moved = Pending + Started + Completed, so a WorkID opened
        # in the range and not finished yet is listed and counted as well —
        # before, only WorkIDs completed in the range (or with a PNA) showed.
        opened_in = [func.coalesce(WorkOrder.assigned_at, WorkOrder.created_at).isnot(None)]
        if wf:
            done_in.append(WorkOrder.completed_at >= wf)
            pna_in.append(DevicePNAPart.marked_at >= wf)
            opened_in.append(func.coalesce(WorkOrder.assigned_at, WorkOrder.created_at) >= wf)
        if w_end:
            done_in.append(WorkOrder.completed_at <= w_end)
            pna_in.append(DevicePNAPart.marked_at <= w_end)
            opened_in.append(func.coalesce(WorkOrder.assigned_at, WorkOrder.created_at) <= w_end)
        # Nothing from after the range (2026-12-07, Pankaj): a WorkID opened
        # (or PNA-marked) in the range but completed / reassigned AFTER it is
        # left out entirely — of the table, the cards and the export alike —
        # so no 4 / 5 Dec row shows on a 3 Dec view. Still open today = listed.
        if w_end:
            not_after = or_(WorkOrder.completed_at.is_(None), WorkOrder.completed_at <= w_end)
            opened_in.append(not_after)
            pna_in.append(not_after)
        stmt = stmt.where(or_(and_(*done_in), and_(*opened_in), exists().where(*pna_in)))

    # Stage filter in SQL, BEFORE the row cap (2026-10-27): same rule as the
    # table's Stage column (_displayed_stage_clause), so a Stage-only view
    # loads every row of that stage, not just those among the latest 3,000.
    # The exact Python filter further down still runs and agrees with it.
    _code_stage = _build_code_stage()
    stage_vals = _multi(cosmetic_stage)
    if stage_vals:
        stmt = stmt.where(_displayed_stage_clause(stage_vals, _code_stage))

    is_admin = current_user.role.value == "admin"

    # ── Row visibility (item 33): admin sees everyone; a Group Config manager
    # sees every team member's WorkID records — transitively, so a manager of
    # managers sees every level down the chain (utils/attendance_groups.
    # managed_usernames), across every group they manage, not just one;
    # anyone else sees only their own. ───────────────────────────────────────
    if not is_admin:
        team = await managed_usernames(db, current_user.username)
        visible_usernames = set(team) | {current_user.username}
        stmt = stmt.where(WorkOrder.assigned_username.in_(visible_usernames))
    # Every filter except Scrap Type — the Total Scrap tile counts from this
    # (2026-10-24), so it isn't stuck at 0 under the default "No Scrap".
    stmt_any_scrap = stmt
    if scrap_clause is not None:
        stmt = stmt.where(scrap_clause)

    # ── Row cap on the base WorkOrder query (2026-09-15 — "table taking too
    # much time to load"): the unfiltered default view previously fetched
    # EVERY WorkOrder ever created (no LIMIT at all), then did per-device
    # Asset-History processing over all of them before Stage/Completed-Date
    # even get applied (those are Python-side filters, see below) — the
    # slowest page views were exactly the common "just open the page" case.
    # Capped to the most recent MAIN_ROW_CAP, with a visible truncation
    # notice rather than a silent cut.
    main_total = (await db.execute(
        select(func.count()).select_from(stmt.subquery())
    )).scalar() or 0
    main_truncated = row_cap is not None and main_total > row_cap
    full_stmt = stmt            # every matching WorkID — the tiles count these (see below)
    if row_cap is not None:
        stmt = stmt.limit(row_cap)

    rows = (await db.execute(stmt)).all()
    device_ids = [d.id for _, d in rows if d is not None]

    finalqc_date_map = {}
    # ── Asset History (Device Detail's "From"/"To"/"By"/"When" table) — Stage,
    # Completed Date and Assigned Engineer below read a StageMovement rather
    # than the device's live current_stage / WorkOrder.completed_at /
    # WorkOrder.assigned_name. movements_by_device holds EVERY movement per
    # device (not just the latest) so each WorkID below can be matched to its
    # own — see _movement_for_work_order. ────────────────────────────────────
    movements_by_device = {}
    display_name_by_username = {}
    if device_ids:
        # Date each device was sent to Final QC (latest movement to final_qc)
        fq_rows = []
        for _c in _chunks(device_ids):
            fq_rows += (await db.execute(
                select(StageMovement.device_id, func.max(StageMovement.moved_at))
                .where(StageMovement.device_id.in_(_c),
                       StageMovement.to_stage == DeviceStage.final_qc)
                .group_by(StageMovement.device_id)
            )).all()
        for did, moved in fq_rows:
            finalqc_date_map[str(did)] = moved

        # Only the five columns this page reads (2026-10-15 — "page taking too
        # much time to load"): every movement of up to MAIN_ROW_CAP devices
        # used to be built as a full StageMovement ORM object, by far the
        # heaviest step of the request. Plain rows keep the same attribute
        # names (mv.from_stage, mv.moved_at, mv.moved_by, mv.notes), so the
        # matching logic below is unchanged.
        move_rows = []
        for _c in _chunks(device_ids):
            move_rows += (await db.execute(
                select(StageMovement.device_id, StageMovement.from_stage, StageMovement.to_stage,
                       StageMovement.moved_at, StageMovement.moved_by, StageMovement.notes)
                .where(StageMovement.device_id.in_(_c))
                .order_by(StageMovement.moved_at.asc())
            )).all()
        move_rows.sort(key=lambda m: (m.moved_at is None, m.moved_at or datetime.min))
        for mv in move_rows:
            if _is_l3l4_request_movement(mv):
                continue
            movements_by_device.setdefault(str(mv.device_id), []).append(mv)

        usernames = ({mv.moved_by for mv in move_rows if mv.moved_by}
                     | {wo.assigned_username for wo, _d in rows if wo.assigned_username})
        if usernames:
            u_rows = (await db.execute(
                select(User.username, User.full_name).where(User.username.in_(usernames))
            )).all()
            display_name_by_username = {uname: full for uname, full in u_rows}

    def _live_name(username, snapshot=None):
        """Engineer shown for a WorkID (2026-10-30): the user's CURRENT Full
        Name, so renaming someone in User Management updates every past
        WorkID here and in the Team Productivity export (one Staff Summary
        row per person). The name stored on the WorkID is only the fallback
        for an account that no longer exists."""
        live = (display_name_by_username.get(username) or "").strip() if username else ""
        return live or (snapshot or "").strip() or username or "—"

    # L3/L4 repair and the Stress-Test hand-off (routers/repair.py:
    # request_l3l4 / l1l2_complete_to_stress) create an "L3L4-"/"STRS-"
    # WorkOrder to make the assignment visible here. request_l3l4 does now
    # also write a StageMovement (added after this comment, to move
    # current_stage to L3 so the tag drops off /repair/l1) but it's filtered
    # out of movements_by_device above by _is_l3l4_request_movement — it's
    # L1/L2-side bookkeeping, not the L3/L4 engineer's own activity, and must
    # not be matched here as if it were one (2026-09-22: it was leaking
    # through as a phantom backfilled row attributed to the L1/L2 requester,
    # duplicate to the L3L4- WorkOrder row already showing the request under
    # the assigned L3/L4 engineer below). _movement_for_work_order below
    # therefore has no real movement to match and falls back to the device's overall
    # latest movement, which can be from long before this WorkID even
    # existed (2026-09-15 — reported as "L3/L4 WorkIDs not showing": a
    # completed L3L4- WorkOrder was rendering Stage/Completed/Engineer from
    # an unrelated stage the device passed through BEFORE reaching L1, so it
    # never matched a Stage-filtered search for "L3 Repair"). These two
    # prefixes carry their own accurate stage/completed_at/engineer directly
    # on the WorkOrder row, so read from there instead of Asset History.
    _HANDOFF_STAGE = {"L3L4-": DeviceStage.l3, "STRS-": DeviceStage.qc_check}

    def _handoff_stage(wo):
        for prefix, stage in _HANDOFF_STAGE.items():
            if wo.work_id and wo.work_id.startswith(prefix):
                return stage
        return None

    def _movement_for_work_order(wo, dev_movements):
        """Pick the StageMovement that actually corresponds to this WorkID,
        not just the device's overall-latest one. A completed WorkOrder is
        matched to the movement whose moved_at is nearest its completed_at
        (the two are stamped moments apart in the same request — see module
        docstring); a still-pending WorkOrder has no closing movement yet, so
        it falls back to the device's latest as a best-effort hint."""
        if not dev_movements:
            return None
        if wo.completed_at:
            return min(
                dev_movements,
                key=lambda m: abs((m.moved_at - wo.completed_at).total_seconds())
                if m.moved_at else float("inf"),
            )
        return dev_movements[-1]

    # ── Reassigned WorkIDs (2026-10-23) ─────────────────────────────────────
    # Pick This / Change Engineer / a stage move take a tag off its engineer:
    # their WorkID is closed as "reassigned", not completed. Such a row shows
    # the stage stored ON the WorkID (the nearest Asset History movement is the
    # pick/move itself, which mislabelled e.g. a Masking WorkID "L1/L2
    # Repair"), no Completed Date, and who took it over: the WorkID opened
    # for the same tag within a minute, else the stage move at that moment.
    # (_code_stage is built above, before the row cap — _build_code_stage.)
    def _wo_stage(wo):
        st = _code_stage.get((wo.stage or "").strip())
        return (st.value, STAGE_LABELS.get(st, st.value)) if st else (wo.stage or "", (wo.stage or "—").upper())

    successor_by_wo = {}
    _re_devs = {wo.device_id for wo, _d in rows if wo.status == "reassigned" and wo.completed_at}
    if _re_devs:
        _others = []
        for _c in _chunks(_re_devs):
            _others += (await db.execute(
                select(WorkOrder.id, WorkOrder.device_id, WorkOrder.assigned_at,
                       WorkOrder.assigned_name, WorkOrder.assigned_username)
                .where(WorkOrder.device_id.in_(_c), WorkOrder.stage != "asgn")
            )).all()
        for wo, _d in rows:
            if wo.status != "reassigned" or not wo.completed_at:
                continue
            near = [o for o in _others if o.device_id == wo.device_id and o.id != wo.id and o.assigned_at
                    and abs((o.assigned_at - wo.completed_at).total_seconds()) <= 60]
            if near:
                o = min(near, key=lambda o: abs((o.assigned_at - wo.completed_at).total_seconds()))
                successor_by_wo[wo.id] = "to " + (_live_name(o.assigned_username, o.assigned_name)
                                                  if (o.assigned_username or o.assigned_name) else "unassigned")
            else:
                mvs = [m for m in movements_by_device.get(str(wo.device_id), []) if m.moved_at
                       and abs((m.moved_at - wo.completed_at).total_seconds()) <= 60]
                if mvs:
                    m = min(mvs, key=lambda m: abs((m.moved_at - wo.completed_at).total_seconds()))
                    who = display_name_by_username.get(m.moved_by) or m.moved_by or ""
                    successor_by_wo[wo.id] = ("moved to " + STAGE_LABELS.get(m.to_stage, getattr(m.to_stage, "value", "") or "")
                                              + (f" by {who}" if who else ""))

    # Scrap column: the scrap note matched to each closed L3L4- WorkID, and
    # (2026-10-27) the "Back to Inventory" note matched to each closed L1/L2
    # WorkID of a scrapped tag — same rule as _scrap_exists.
    scrap_by_wo = {}
    _closed = [(wo, _SCRAP_NOTE_L34) for wo, _d in rows
               if (wo.work_id or "").startswith("L3L4-") and wo.completed_at]
    _closed += [(wo, _SCRAP_NOTE_L12) for wo, _d in rows if _is_l12_wo(wo) and wo.completed_at]
    if _closed:
        from sqlalchemy import or_ as _or
        _notes = []
        for _c in _chunks({wo.device_id for wo, _p in _closed}):
            _notes += (await db.execute(
                select(StageMovement.device_id, StageMovement.moved_at, StageMovement.notes)
                .where(StageMovement.device_id.in_(_c),
                       _or(*[StageMovement.notes.like(p.format(lb) + "%")
                             for p in (_SCRAP_NOTE_L34, _SCRAP_NOTE_L12) for lb in SCRAP_TYPES.values()]))
            )).all()
        for wo, prefix in _closed:
            near = [n for n in _notes if n.device_id == wo.device_id and n.moved_at
                    and n.notes.startswith(prefix.format(""))
                    and abs(n.moved_at - wo.completed_at) <= _SCRAP_WINDOW]
            if near:
                n = min(near, key=lambda n: abs((n.moved_at - wo.completed_at).total_seconds()))
                scrap_by_wo[wo.id] = next((lb for lb in SCRAP_TYPES.values()
                                           if n.notes.startswith(prefix.format(lb))), "")

    today = app_now()
    items = []
    for wo, dev in rows:
        did = str(wo.device_id)
        start = wo.assigned_at or wo.created_at
        finalqc_dt = finalqc_date_map.get(did)

        handoff_stage = _handoff_stage(wo)
        reassigned_at = wo.completed_at if wo.status == "reassigned" else None
        if (wo.stage or "").strip() == PSIQC_CODE:
            # Pre-Sale IQC (2026-10-29): no stage movement — the WorkID's own
            # stage, engineer and close time.
            stage_value, stage_label = PSIQC_STAGE, PSIQC_LABEL
            movement_completed_at = wo.completed_at if wo.status == "completed" else None
            movement_engineer = _live_name(wo.assigned_username, wo.assigned_name)
            engineer_username = wo.assigned_username
        elif reassigned_at:
            stage_value, stage_label = _wo_stage(wo)
            movement_completed_at = None
            movement_engineer = _live_name(wo.assigned_username, wo.assigned_name)
            engineer_username = wo.assigned_username
        elif handoff_stage:
            stage_value = handoff_stage.value
            stage_label = STAGE_LABELS.get(handoff_stage, handoff_stage.value)
            movement_completed_at = wo.completed_at
            movement_engineer = _live_name(wo.assigned_username, wo.assigned_name)
            engineer_username = wo.assigned_username
        else:
            mv = _movement_for_work_order(wo, movements_by_device.get(did, []))
            own = _code_stage.get((wo.stage or "").strip()) if _is_open(wo.status) else None
            if own is not None:
                # Still-open WorkID (2026-10-28): the work is at the stage stored
                # ON it. Since WorkIDs open when a tag ARRIVES, the device's
                # latest movement is that arrival, whose From stage is the stage
                # it came from (an L1/L2 WorkID after a Stress Fail showed
                # "Stress Test").
                stage_value, stage_label = own.value, STAGE_LABELS.get(own, own.value)
                movement_engineer, engineer_username = "—", wo.assigned_username
            elif mv:
                stage_value = mv.from_stage.value if mv.from_stage else ""
                stage_label = STAGE_LABELS.get(mv.from_stage, mv.from_stage.value if mv.from_stage else "—")
                movement_engineer = (display_name_by_username.get(mv.moved_by) or mv.moved_by) if mv.moved_by else "—"
                engineer_username = mv.moved_by
            else:
                stage_value, stage_label, movement_engineer = "", "—", "—"
                engineer_username = wo.assigned_username
            # Assigned Engineer is the user the WorkID was ASSIGNED TO. The
            # movement's "By" is only who clicked the move — often an admin
            # bulk-moving or reassigning someone else's tag (2026-10-07: a WorkID
            # assigned to Saroj showed Chandrabhan because an admin bulk-moved
            # the tag). Falls back to the movement's user for WorkIDs with no
            # assignee (receiving / unassigned queue rows).
            if wo.assigned_username:
                movement_engineer = _live_name(wo.assigned_username, wo.assigned_name)
                engineer_username = wo.assigned_username
            # Completed Date only reflects a genuine hand-off: the WorkOrder
            # itself must actually be completed (wo.completed_at set). A
            # still-open WorkOrder means the tag is still with THIS engineer
            # -- it hasn't moved to another stage or been reassigned yet --
            # so it stays blank rather than falling back to the device's
            # latest (possibly unrelated) StageMovement as a "best guess".
            movement_completed_at = mv.moved_at if (mv and wo.completed_at) else None
        # Aging = days from Assigned Date, counting up every day the WorkID
        # stays open -- and freezing at whatever it reached the moment the
        # WorkID is genuinely completed (2026-09-19 clarification: it's a
        # running counter, not blank, while still with this engineer; only
        # Completed Date itself stays blank until then).
        aging_end = movement_completed_at or reassigned_at or today
        days = max(0, (aging_end.date() - start.date()).days) if start else None
        # Waiting = an open WorkID nobody has picked yet (2026-10-27, one
        # WorkID per visit: a tag arrives at L1/L2, L3/L4, Stress or Final QC
        # with a pending, unassigned WorkID). Shown as "Not picked", never
        # under the person who happened to move the tag.
        # Held = a user id OR a username (older WorkIDs carry only the name).
        waiting = (wo.status not in ("completed", "reassigned") and wo.assigned_user_id is None
                   and not (wo.assigned_username or "").strip())
        if waiting:
            movement_engineer, engineer_username = "Not picked", None
        _grp = _stage_group(stage_value)
        if _grp == "cosmetic":
            qc_res, qc_at = _cosmetic_result(wo, movements_by_device.get(did, []), today)
        elif wo.status == "completed":
            qc_res = _qc_result(wo, movements_by_device.get(did, []), _grp)
            qc_at = wo.completed_at if qc_res else None
        else:
            qc_res, qc_at = "", None
        items.append({
            "row_key": f"wo-{wo.work_id}",
            "qc_result": qc_res,
            "qc_at": qc_at,
            "moved_at": wo.created_at,          # Movement Date: when the tag arrived / was handed over
            "waiting": waiting,
            "work_id": wo.work_id,
            "device_id": wo.device_id,
            "barcode": wo.barcode or (dev.barcode if dev else "—"),
            "model": (dev.model or dev.brand) if dev else "—",
            "brand": (dev.brand if dev else None),
            "stage_label": stage_label,
            "stage_value": stage_value,
            # The stage the WorkID itself was created for (stage tiles and
            # the export summaries, 2026-10-27) — same rule as the SQL count.
            "wid_stage": _wid_stage_value(wo.work_id, wo.stage, _code_stage),
            # Effective status for the tiles: an open L1/L2 WorkID whose tag
            # shows "Repair Started" is ongoing even if the WorkID itself was
            # left "pending" (L1/L2 Start didn't update it before 2026-10-23).
            "wo_status": ("in_progress" if (wo.status == "pending" and (wo.stage or "") in ("l1", "l2")
                                            and dev is not None and dev.l1l2_status == "Repair Started")
                          else wo.status),
            "start": start,
            "assigned_date": start,
            "finalqc": finalqc_dt,
            "completed_at": movement_completed_at,
            "wo_completed_at": wo.completed_at,
            "days": days,
            "ongoing": movement_completed_at is None and reassigned_at is None,
            "reassigned_at": reassigned_at,
            "reassigned_to": successor_by_wo.get(wo.id, ""),
            "scrap": scrap_by_wo.get(wo.id, ""),
            "notes": (dev.notes if dev else None),
            # No engineer ever held it (closed when the tag moved on, or never
            # picked): "Not picked", not "—" (2026-11-22, Pankaj).
            "engineer": movement_engineer if (movement_engineer or "").strip() not in ("", "—") else "Not picked",
            "engineer_username": engineer_username,
        })

    # One Cosmetic exit = one Pass / Fail (2026-10-28): a tag has a WorkID per
    # Cosmetic sub-stage, and several can overlap the exit move — only the
    # WorkID that move closed (completed nearest it) keeps the result.
    _keep = _cosmetic_exit_owners(
        (it["row_key"], it["device_id"], it["qc_at"], it["wo_completed_at"])
        for it in items if it.get("qc_at") and _stage_group(it.get("stage_value")) == "cosmetic")
    for it in items:
        if it.get("qc_at") and _stage_group(it.get("stage_value")) == "cosmetic" and it["row_key"] not in _keep:
            it["qc_result"], it["qc_at"] = "", None

    # Lot Number (export column) — one lookup covering every device in
    # `items`, rather than joining Lot into the WorkOrder query above.
    all_device_ids = {it["device_id"] for it in items if it.get("device_id")}
    lot_number_by_device = {}
    grn_by_device = {}
    if all_device_ids:
        lot_rows = []
        for _c in _chunks(all_device_ids):
            lot_rows += (await db.execute(
                select(Device.id, Lot.lot_number, Device.grn_number)   # GRN column (2026-12-22)
                .join(Lot, Device.lot_id == Lot.id, isouter=True)
                .where(Device.id.in_(_c))
            )).all()
        lot_number_by_device = {str(did): ln for did, ln, _g in lot_rows if ln}
        grn_by_device = {str(did): g for did, _l, g in lot_rows if g}
    for it in items:
        it["lot_number"] = lot_number_by_device.get(str(it.get("device_id")), "—")
        it["grn_number"] = grn_by_device.get(str(it.get("device_id")), "")

    # PNA (Part Not Available) — one lookup for every device in `items`.
    pna_by_device, pna_hist_by_device = {}, {}
    for _c in _chunks(all_device_ids):
        pna_by_device.update(await active_pna_parts(db, set(_c)))
        pna_hist_by_device.update(await pna_history(db, set(_c)))
    for it in items:
        it.update(_pna_fields(pna_by_device.get(it.get("device_id"), [])))
        it["pna_history"] = _pna_history_lines(
            pna_hist_by_device.get(it.get("device_id"), []),
            it.get("assigned_date"), it.get("completed_at"))
        it["pna_history_text"] = _pna_history_text(it["pna_history"])

    # ── Completed Date / Stage / Exclude Admin filters — applied here (not in
    # the SQL stmt above) so they narrow the SAME values the Completed Date
    # and Stage columns display (Asset History's When/From), not the
    # WorkOrder/Device columns those columns no longer read from. ─────────
    if stage_vals:
        items = [it for it in items if it["stage_value"] in stage_vals]
    if cf:
        items = [it for it in items if it["completed_at"] and it["completed_at"] >= cf]
    if ct:
        ct_end = ct.replace(hour=23, minute=59, second=59)
        items = [it for it in items if it["completed_at"] and it["completed_at"] <= ct_end]
    # Pre-Sale QC rows: Pass / Fail per WorkID (2026-11-21) — the result picked
    # in Mark Complete, from that WorkID's PRE_SALE_IQC_COMPLETED audit entry.
    _ps_done = {str(it.get("device_id")): it for it in items
                if _stage_group(it.get("stage_value")) == "pre_sale_iqc" and it.get("wo_status") == "completed"}
    if _ps_done:
        import json as _json
        from models.engines import AuditLog
        _by_wid = {}
        for it in _ps_done.values():
            _by_wid.setdefault(it.get("workid") or it.get("work_id"), it)
        _keys = list(_ps_done)
        for _i in range(0, len(_keys), 2000):
            for _rid, _nv in (await db.execute(
                    select(AuditLog.record_id, AuditLog.new_value)
                    .where(AuditLog.action == "PRE_SALE_IQC_COMPLETED", AuditLog.record_id.in_(_keys[_i:_i + 2000])))).all():
                try:
                    _v = _json.loads(_nv or "{}") or {}
                except (TypeError, ValueError):
                    continue
                _it = _by_wid.get(_v.get("work_id"))
                if _it is not None and _v.get("result") in ("pass", "fail"):
                    _it["qc_result"] = _v["result"]
                    _it["qc_at"] = _it.get("completed_at") or _it.get("wo_completed_at")
        # Completed before Pass / Fail existed: no result saved — Pass (2026-12-01).
        for _it in _ps_done.values():
            if not _it.get("qc_result"):
                _it["qc_result"] = "pass"
                _it["qc_at"] = _it.get("completed_at") or _it.get("wo_completed_at")
    _w_range = ((wf or datetime(1900, 1, 1)),
                (wt.replace(hour=23, minute=59, second=59) if wt else datetime(2999, 1, 1))) if (wf or wt) else None
    if wf or wt:
        w_lo = wf or datetime.min
        w_hi = wt.replace(hour=23, minute=59, second=59) if wt else datetime.max
        for it in items:
            if it.get("wo_status") == "completed":
                done_at = it.get("completed_at") or it.get("wo_completed_at")
                # completed AFTER the range = still in progress then (a completed
                # WorkID with no date stays completed, 2026-11-20)
                if done_at and not (w_lo <= done_at <= w_hi):
                    it["count_status"] = "in_progress"
                    # Completed outside the range: no date shown (2026-12-07,
                    # Pankaj) — nothing from outside the filter appears.
                    it["completed_at"] = None
                    it["wo_completed_at"] = None
                    # A scrap decision made outside the range is not that
                    # range's Scrap either (2026-12-07, Pankaj): the WorkID was
                    # still open then, like any other completion. The decision
                    # stays visible (scrap_later) for the export's Scrap column.
                    if it.get("scrap"):
                        it["scrap_later"], it["scrap"] = it["scrap"], ""
            if it.get("qc_result") and not (it.get("qc_at") and w_lo <= it["qc_at"] <= w_hi):
                it["qc_result"] = ""      # Pass / Fail happened outside the range
    if exclude_admin:
        admin_usernames = set((await db.execute(
            select(User.username).where(User.role == UserRole.admin)
        )).scalars().all())
        items = [it for it in items if it.get("engineer_username") not in admin_usernames]

    # Sorted by Assigned Date (2026-09-18 — was completed_at-first, which put
    # completed rows out of Assigned Date order whenever their completed_at
    # diverged from assigned_date).
    items.sort(key=lambda it: it["assigned_date"] or datetime.min, reverse=True)

    # ── Card Count tiles — computed from the SAME filtered `items` list, so
    # every filter above (including Completed From/To and Stage) narrows the
    # tiles exactly as it narrows the table. "Assigned" and "Completed" read
    # WorkOrder.status directly (its own pending/in_progress/completed
    # values) rather than the page's separate Final-QC-movement-based
    # "ongoing" concept or completed_at, since those are three genuinely
    # different signals on this page. ──────────────────────────────────────
    # 2026-10-15: tiles by WorkOrder.status (pending = assigned, not started;
    # in_progress = engineer has started; completed). WorkID tiles count
    # rows; Tag tiles count distinct Tag Numbers with a WorkID in that status.
    # WorkIDs, not distinct tags (2026-10-28, Pankaj): each tile counts the
    # rows clicking it shows. A WorkID closed by a scrap decision is stored as
    # "completed" but counted under Scrap, not Completed (2026-10-27).
    def _rows(status):
        return sum(1 for it in items
                   if _count_status(it) == status and not (status == "completed" and it.get("scrap")))
    if main_truncated:
        # More WorkIDs match than the table loads (MAIN_ROW_CAP): count the
        # tiles in SQL over ALL of them, with the same filters, instead of
        # just the loaded rows (2026-10-23 — "Ongoing tile not calculating":
        # older open WorkIDs fell outside the loaded rows and were missed).
        tile_counts = await _sql_tile_counts(
            db, full_stmt, stage_vals=stage_vals, cf=cf, ct=ct,
            exclude_admin=bool(exclude_admin), code_stage=_code_stage, w_range=_w_range)
    else:
        tile_counts = None
    # Total Scrap (WorkIDs with an L3/L4 scrap decision, Scrap Type filter
    # ignored) and Total Customer Return (distinct tags a customer returned),
    # 2026-10-24 — both over every matching WorkID, not just loaded rows.
    from models.sales import Return
    scrap_q = _sql_filtered(stmt_any_scrap.where(_scrap_exists(*SCRAP_TYPES.values())),
                            stage_vals, cf, ct, bool(exclude_admin), _code_stage).subquery()
    # WorkIDs (2026-10-28; were distinct tags), like the Scrap rows in the table.
    total_scrap = (await db.execute(select(func.count()).select_from(scrap_q))).scalar() or 0
    # Customer Return (2026-11-21, Pankaj): TAGS (laptops, distinct) on the
    # page's WorkIDs whose customer return (not rejected) was logged on the
    # selected Work Date / within the range — sold-again tags included.
    # No Work Date filter → any return on file. Reassigned WorkIDs never count.
    from models.sales import Return as _Ret

    async def _returned_in_range(dids):
        out = set()
        for c in _chunks({d for d in dids if d}):
            q = select(_Ret.device_id).where(
                _Ret.device_id.in_(c), func.coalesce(_Ret.approval_status, "pending") != "rejected")
            if _w_range:
                q = q.where(_Ret.return_date >= _w_range[0], _Ret.return_date <= _w_range[1])
            out.update((await db.execute(q.distinct())).scalars().all())
        return out
    if main_truncated:
        cr_q = _sql_filtered(full_stmt, stage_vals, cf, ct, bool(exclude_admin), _code_stage).subquery()
        _all_dids = (await db.execute(
            select(WorkOrder.device_id).where(WorkOrder.id.in_(select(cr_q.c.id)),
                                              WorkOrder.status != "reassigned").distinct())).scalars().all()
        total_cust_return = len(await _returned_in_range(_all_dids))
    _ret_set = await _returned_in_range(it.get("device_id") for it in items)
    for it in items:
        it["cust_return"] = it.get("device_id") in _ret_set
    if not main_truncated:
        total_cust_return = len({it.get("device_id") for it in items
                                 if it["cust_return"] and _count_status(it) != "reassigned"})

    tile_counts = tile_counts or {
        "open_workids": sum(1 for it in items if _count_status(it) not in ("completed", "reassigned")),
        "closed_workids": sum(1 for it in items if _count_status(it) in ("completed", "reassigned")),
        "reassigned_workids": sum(1 for it in items if it["wo_status"] == "reassigned"),
        "open_tags": _rows("pending"),
        "waiting_tags": sum(1 for it in items if it.get("waiting")),
        # Assigned Tags tile (2026-10-27): every tag given a WorkID in this
        # view, whatever its status now — same rule as the stage tiles. It
        # used to count only not-yet-started ("pending") WorkIDs, which read
        # 0 under a Completed date range while the stage tiles showed hundreds.
        "assigned_tags": len({it.get("barcode") for it in items}),
        # Ongoing = every open WorkID — not started, started or waiting on a
        # PNA part (2026-10-28; was "in_progress" only, which left the
        # not-started / PNA WorkIDs out of every tile).
        # Assigned / Completed / Ongoing count distinct TAGS (2026-10-30,
        # Pankaj; were WorkIDs). A tag can be both Completed (one stage
        # done) and Ongoing (open at the next stage).
        "ongoing_tags": len({it.get("barcode") for it in items
                             if _count_status(it) not in ("completed", "reassigned")}),
        "completed_tags": len({it.get("barcode") for it in items
                               if _count_status(it) == "completed" and not it.get("scrap")}),
        # Tags whose PNA column shows the PNA badge (active PNA part), after
        # the same filters as the table — tags, like every other tile
        # (2026-10-28; was rows, so it could exceed Assigned Tags).
        # Open WorkIDs waiting on a part — a part of Ongoing (2026-11-20).
        "total_pna": sum(1 for it in items if it.get("pna")
                         and _count_status(it) not in ("completed", "reassigned")),
    }
    tile_counts["total_scrap"] = total_scrap
    tile_counts["total_cust_return"] = total_cust_return
    # Stage tiles (2026-10-27): L1/L2, L3/L4, Stress, Cosmetic, Final QC.
    if main_truncated:
        stage_tiles = await _sql_stage_tile_counts(
            db, full_stmt, stage_vals=stage_vals, cf=cf, ct=ct,
            exclude_admin=bool(exclude_admin), code_stage=_code_stage, w_range=_w_range)
    else:
        stage_tiles = _stage_tile_counts_from_items(items)

    # Cosmetic Pass / Fail from the moves themselves (2026-11-02): distinct
    # tags moved out of any Cosmetic stage in the Work Date range — to Final
    # QC = Pass, back to L1/L2 / L3/L4 = Fail. It used to need a Cosmetic
    # WorkID still open at that moment, but the last one (Water Sanding)
    # closes when the tag reaches Cosmetic Completed and the tag often waits
    # there before Final QC, so most passes were missed. Engineer / Tag /
    # WorkID / Stage filters and a non-admin's visibility narrow it to the
    # tags of this view.
    # Cosmetic "Pending" used to be a live count of tags in Cosmetic right now,
    # unfiltered (2026-11-03). Since 2026-11-20 every card line follows the
    # page's filters and adds up: Moved = Pending + Started + Completed.
    if _w_range and "cosmetic" in stage_tiles:
        from sqlalchemy import distinct as _distinct
        mq = (select(StageMovement.to_stage, func.count(_distinct(StageMovement.device_id)))
              .where(StageMovement.from_stage.in_([DeviceStage(v) for v in _COSMETIC_VALUES]),
                     StageMovement.to_stage.in_([DeviceStage(v) for v in _COSMETIC_EXIT_TO]),
                     StageMovement.moved_at >= _w_range[0], StageMovement.moved_at <= _w_range[1])
              .group_by(StageMovement.to_stage))
        # Engineer filter and a non-admin's team are applied to the CREDIT
        # below (2026-11-03): the tag's last Cosmetic WorkID may have closed
        # before the Work Date range (it waits in Cosmetic Completed), so
        # "tags in this view" missed passes a manager's team had earned.
        # Tag / WorkID match the tag directly (its WorkIDs may all have closed
        # before the range). The Stage filter is applied to the credited
        # WorkID's stage below (2026-11-03), for the same reason — it used
        # "tags in this view" and dropped passes whose last WorkID closed
        # before the range (85 Pass without the filter, 77 with it).
        if tag:
            mq = mq.where(StageMovement.device_id.in_(
                select(WorkOrder.device_id).where(WorkOrder.barcode.ilike(f"%{tag.strip()}%"))))
        if workid:
            mq = mq.where(StageMovement.device_id.in_(
                select(WorkOrder.device_id).where(WorkOrder.work_id.ilike(f"%{workid.strip()}%"))))
        # Credited to the engineer of the tag's last Cosmetic WorkID before
        # the move — the move itself is mostly made by a supervisor. Falls
        # back to the person who moved it when the tag had no Cosmetic WorkID.
        mq2 = mq.with_only_columns(StageMovement.device_id, StageMovement.moved_by,
                                   StageMovement.to_stage, StageMovement.moved_at,
                                   StageMovement.from_stage).group_by(None)
        _mv = (await db.execute(mq2)).all()
        _cos_codes = [c for c, st in _code_stage.items()
                      if getattr(st, "value", st) in _COSMETIC_VALUES]
        _wos: dict = {}
        _dids = list({r[0] for r in _mv})
        for i in range(0, len(_dids), 2000):
            for did, uname, cat, wid, wst, done in (await db.execute(
                    select(WorkOrder.device_id, WorkOrder.assigned_username, WorkOrder.created_at,
                           WorkOrder.work_id, WorkOrder.stage, WorkOrder.completed_at)
                    .where(WorkOrder.device_id.in_(_dids[i:i + 2000]),
                           WorkOrder.stage.in_(_cos_codes),
                           WorkOrder.assigned_username.isnot(None)))).all():
                _st = _code_stage.get(wst)
                _wos.setdefault(did, []).append((cat, uname, wid, getattr(_st, "value", _st), done))
        _visits = await _cosmetic_visits(db, _dids)
        # One credit per tag and verdict (its latest such move): distinct
        # tags moved to Final QC = Pass, back to L1/L2 / L3/L4 = Fail.
        _last: dict = {}
        for did, mover, to, at, frm in _mv:
            to_v = getattr(to, "value", to)
            if (did, to_v) not in _last or at > _last[(did, to_v)][0]:
                _last[(did, to_v)] = (at, mover, "pass" if to_v == "final_qc" else "fail",
                                      getattr(frm, "value", frm))
        _allowed = {engineer} if engineer else (None if is_admin else visible_usernames)
        by_mover: dict = {}
        credit: dict = {}          # work_id (or "dev:<id>") -> verdict, for the Tag Summary
        credit_nowid: dict = {}    # device_id -> (verdict, mover, moved_at): no Cosmetic WorkID
        fail_credit: list = []     # (device_id, moved_at, who, work_id) — each Fail the card counts (2026-12-11)
        _pass = _fail = 0
        _exited: set = set()        # laptops that left Cosmetic in the range (2026-11-21)
        for (did, _to), (at, mover, v, frm_v) in _last.items():
            prior = [w for w in _wos.get(did, ()) if w[0] and w[0] <= at
                     and _this_visit(_visits.get(did), at, w[0], w[4])]
            top = max(prior, key=lambda w: w[0]) if prior else None
            who = top[1] if top else (mover or "—")
            if _allowed is not None and who not in _allowed:
                continue
            # Stage filter: the credited WorkID's stage (no WorkID: the stage
            # the tag left Cosmetic from).
            if stage_vals and (top[3] if top else frm_v) not in stage_vals:
                continue
            by_mover.setdefault(who, {"pass": 0, "fail": 0})[v] += 1
            credit[top[2] if top else f"dev:{did}"] = v
            if not top:
                credit_nowid[did] = (v, who, at)
            if v == "fail":
                fail_credit.append((did, at, who, top[2] if top else None))
            if v == "pass":
                _pass += 1
            else:
                _fail += 1
            _exited.add(did)
        # Tags Assigned / Tags Completed (2026-11-03): tags that ARRIVED in
        # Cosmetic (moved into Cosmetic Received) and tags that FINISHED it
        # (moved into Cosmetic Completed) in the Work Date range, one per tag.
        # Assigned is credited to the tag's first Cosmetic WorkID after it
        # arrived, Completed to its last one before it finished (else the
        # person who moved it) — Engineer / team / Stage filters as for Pass.
        # Before, both counted tags with any Cosmetic WorkID finished in the
        # range, so they were always equal.
        def _into(to_stage):
            q = (select(StageMovement.device_id, StageMovement.moved_by, StageMovement.moved_at)
                 .where(StageMovement.to_stage == to_stage, StageMovement.from_stage != to_stage,
                        StageMovement.moved_at >= _w_range[0], StageMovement.moved_at <= _w_range[1]))
            if tag:
                q = q.where(StageMovement.device_id.in_(
                    select(WorkOrder.device_id).where(WorkOrder.barcode.ilike(f"%{tag.strip()}%"))))
            if workid:
                q = q.where(StageMovement.device_id.in_(
                    select(WorkOrder.device_id).where(WorkOrder.work_id.ilike(f"%{workid.strip()}%"))))
            return q
        _arr = (await db.execute(_into(DeviceStage.cosmetic_received))).all()
        _fin = (await db.execute(_into(DeviceStage.cosmetic_completed))).all()
        _more = list({r[0] for r in _arr + _fin} - set(_wos))
        for i in range(0, len(_more), 2000):
            for did, uname, cat, wid, wst in (await db.execute(
                    select(WorkOrder.device_id, WorkOrder.assigned_username, WorkOrder.created_at,
                           WorkOrder.work_id, WorkOrder.stage)
                    .where(WorkOrder.device_id.in_(_more[i:i + 2000]),
                           WorkOrder.stage.in_(_cos_codes),
                           WorkOrder.assigned_username.isnot(None)))).all():
                _st = _code_stage.get(wst)
                _wos.setdefault(did, []).append((cat, uname, wid, getattr(_st, "value", _st)))

        def _flow_count(rows, first_after, stage_if_none):
            n, seen = 0, set()
            for did, mover, at in rows:
                if did in seen:
                    continue
                ws = [w for w in _wos.get(did, ()) if w[0]]
                if first_after:
                    cand = [w for w in ws if w[0] >= at]
                    top = min(cand, key=lambda w: w[0]) if cand else None
                else:
                    cand = [w for w in ws if w[0] <= at]
                    top = max(cand, key=lambda w: w[0]) if cand else None
                who = top[1] if top else (mover or "—")
                # Not picked by a cosmetic engineer yet: counts for a manager's
                # team view (it is their intake), not for one engineer's.
                if _allowed is not None and who not in _allowed and (top or engineer):
                    continue
                if stage_vals and (top[3] if top else stage_if_none) not in stage_vals:
                    continue
                seen.add(did)
                n += 1
            return seen
        _c = stage_tiles["cosmetic"]
        # Per laptop visit (2026-11-21, Pankaj): Moved = Pending + Started +
        # Pass + Fail. Pass / Fail = left Cosmetic in the range (to Final QC /
        # back to repair); of the laptops that arrived and haven't left,
        # Started = a Cosmetic step WorkID open or already at Cosmetic
        # Completed, Pending = not picked up yet.
        _in = _flow_count(_arr, True, "cosmetic_received")
        _done = _flow_count(_fin, False, "cosmetic_completed")
        _still = (_in | _done) - _exited     # arrived or finished in the range, not left yet
        _open_cos = {it.get("device_id") for it in items
                     if _stage_group(it.get("stage_value")) == "cosmetic"
                     and _count_status(it) not in ("completed", "reassigned")}
        _c["finished"] = len(_done)
        _c["started"] = len(_still & (_open_cos | _done))
        _c["pending"] = len(_still) - _c["started"]
        _c["completed"] = _pass + _fail
        _c["assigned"] = _c["pending"] + _c["started"] + _pass + _fail
        _c["moves"] = True
        stage_tiles["cosmetic"]["pass"] = _pass
        stage_tiles["cosmetic"]["fail"] = _fail
        stage_tiles["cosmetic"]["by_mover"] = by_mover
        stage_tiles["cosmetic"]["credit"] = credit
        stage_tiles["cosmetic"]["credit_nowid"] = credit_nowid
        stage_tiles["cosmetic"]["fail_credit"] = fail_credit

    # Cosmetic card (2026-11-22, Pankaj): tags sitting in Cosmetic on the last
    # date — Pending = any Cosmetic stage (Received .. Completed), Started =
    # Cleaning .. Water Sanding; Pass = moved to Final QC (below). Fail stays: tags
    # sent back from Cosmetic to L1/L2 / L3/L4 in the range.
    # Started (2026-11-22, Pankaj — the table's Start Date logic): tags whose
    # WorkID has an engineer (picked / assigned) and a Start Date in the
    # selected date / range — finished or not (Pass / Fail / Scrap is what
    # happened after the start, so they overlap); a tag once per start day.
    # Not Cosmetic (its own rule below) or Returned.
    _s_lo, _s_hi = _day_range(_w_range)
    _started = {}
    for it in items:
        _g = _stage_group(it.get("stage_value"))
        _sd = it.get("assigned_date")
        if (_g in ("l1l2", "l3l4", "stress", "final_qc") and not it.get("waiting")
                and _count_status(it) != "reassigned" and _sd and _s_lo <= _sd <= _s_hi):
            _started.setdefault(_g, set()).add(it.get("device_id") or it.get("barcode"))   # once per range (2026-12-04)
    for _g in ("l1l2", "l3l4", "stress", "final_qc"):
        if _g in stage_tiles:
            stage_tiles[_g]["started"] = len(_started.get(_g, ()))
    if "cosmetic" in stage_tiles:
        _tag_ids = None
        if (tag or "").strip():       # Tag search narrows it to that tag
            _tag_ids = (await db.execute(select(Device.id).where(
                Device.barcode.ilike(f"%{tag.strip()}%")))).scalars().all()
        if (workid or "").strip():    # 2026-12-14: so does a WorkID search (Pass ignored it)
            _wid_ids = set((await db.execute(select(WorkOrder.device_id).where(
                WorkOrder.work_id.ilike(f"%{workid.strip()}%")))).scalars().all())
            _tag_ids = list(_wid_ids if _tag_ids is None else set(_tag_ids) & _wid_ids)
        _st_at = await _stages_at(db, _day_range(_w_range)[1], _tag_ids)
        _cv = list(_st_at.values())
        # Pending = the stage page's own count (2026-11-26) — see _page_pending.
        _pp = await _page_pending(db, _day_range(_w_range)[1], _tag_ids)
        stage_tiles["cosmetic"]["pending"] = _pp["cosmetic"]
        stage_tiles["cosmetic"]["started"] = sum(1 for v in _cv if v in _COSMETIC_VALUES
                                                 and v not in ("cosmetic_received", "cosmetic_completed"))
        # Pass (2026-12-25, Pankaj): tags moved to Final QC in the range, from
        # Cosmetic Completed or straight from a work step (Cleaning .. Water
        # Sanding), on the day of that move. Was: the day the work finished
        # (a work step -> Cosmetic Completed / Final QC). Cosmetic Received ->
        # Final QC (cosmetic skipped) doesn't count: no cosmetic work was done.
        _lo, _hi = _day_range(_w_range)
        # 2026-12-01 (Pankaj): from ANY Cosmetic work step (Cleaning ..
        # Water Sanding), not only Water Sanding — Cleaning's "Cosmetic
        # Complete" / "Move to Final QC" tags were never counted as Pass.
        # Water Sanding -> Painting (paint fail) and moves out of Cosmetic
        # Received / Completed still don't count.
        _pq = (select(StageMovement.device_id, StageMovement.moved_at)
               .where(StageMovement.from_stage.in_(_COSMETIC_WORK_STAGES + [DeviceStage.cosmetic_completed]),
                      StageMovement.to_stage == DeviceStage.final_qc,
                      StageMovement.moved_at >= _lo, StageMovement.moved_at <= _hi))
        if _tag_ids is not None:
            _pq = _pq.where(StageMovement.device_id.in_(list(_tag_ids)))
        # A tag once per day (its latest such move) here, credited to the engineer
        # of its last Cosmetic WorkID before the move, else the person who
        # moved it (2026-12-04): the Team Productivity export lists exactly
        # these tags as Cosmetic Pass, so its sheets add up to this card. The
        # Engineer filter / a non-admin's team narrow it the same way.
        _pday: dict = {}
        for _did, _at, _by in (await db.execute(
                _pq.with_only_columns(StageMovement.device_id, StageMovement.moved_at,
                                      StageMovement.moved_by))).all():
            if _at and ((_did, _at.date()) not in _pday or _at > _pday[(_did, _at.date())][0]):
                _pday[(_did, _at.date())] = (_at, _by)
        _ccodes = [c for c, st in _code_stage.items() if getattr(st, "value", st) in _COSMETIC_VALUES]
        _cw: dict = {}
        _pd = list({k[0] for k in _pday})
        for i in range(0, len(_pd), 2000):
            for _did, _un, _ca, _wid, _dn in (await db.execute(
                    select(WorkOrder.device_id, WorkOrder.assigned_username, WorkOrder.created_at,
                           WorkOrder.work_id, WorkOrder.completed_at)
                    .where(WorkOrder.device_id.in_(_pd[i:i + 2000]), WorkOrder.stage.in_(_ccodes),
                           WorkOrder.assigned_username.isnot(None)))).all():
                _cw.setdefault(_did, []).append((_ca, _un, _wid, _dn))
        _pvisits = await _cosmetic_visits(db, _pd)
        _p_allowed = {engineer} if engineer else (None if is_admin else visible_usernames)
        _pcredit = []
        for (_did, _d), (_at, _by) in sorted(_pday.items(), key=lambda e: e[1][0]):
            _prior = [w for w in _cw.get(_did, ()) if w[0] and w[0] <= _at
                      and _this_visit(_pvisits.get(_did), _at, w[0], w[3])]
            _top = max(_prior, key=lambda w: w[0]) if _prior else None
            _who = _top[1] if _top else (_by or "—")
            if _p_allowed is not None and _who not in _p_allowed:
                continue
            _pcredit.append((_did, _at, _who, _top[2] if _top else None))
        # Card: a tag once for the dates, its latest such move (2026-12-04;
        # was once per day). Every day's move is kept for the Staff Summary.
        _plast: dict = {}
        for _r in _pcredit:
            _plast[_r[0]] = _r              # sorted by time: the latest wins
        stage_tiles["cosmetic"]["pass"] = len(_plast)
        stage_tiles["cosmetic"]["pass_credit"] = sorted(_plast.values(), key=lambda r: r[1])
        stage_tiles["cosmetic"]["pass_credit_days"] = _pcredit
        # The other cards' Pending (2026-11-22, Pankaj): tags sitting on that
        # stage's page on the last date — L1/L2, L3/L4, Stress, Final QC.
        for _g in ("l1l2", "l3l4", "stress", "final_qc"):
            if _g in stage_tiles:
                stage_tiles[_g]["pending"] = _pp[_g]

    # Dark tiles = the stage cards added up (2026-11-20, Pankaj), all WorkIDs
    # (Cosmetic per visit, as on its card): Assigned = Completed + Ongoing +
    # Scrap, and each equals the sum across the cards.
    # 2026-11-21 (Pankaj): four dark tiles, all tags — see _dark_tiles.
    tile_counts["dark"] = await _dark_tiles(db, _w_range, stage_tiles, items)
    stage_tiles["returned"] = await _returned_card(db, _w_range, items)

    # Final QC tile "(Ready for Sale - N)" (2026-10-29): tags moved into
    # Ready for Sale from production in the Work Date range — the same count
    # as the Repair Summary export. Page view only (not the exports).
    # Removed from the table's count line (2026-11-22, Pankaj); the Repair
    # Summary export still lists these tags (_ready_pass_map).
    ready_pass_count = None

    # Repeat Tags (2026-10-28): Tag Numbers on more than one row (WorkID) of
    # this view — over every matching WorkID when the table is capped.
    if main_truncated:
        rq = _sql_filtered(full_stmt, stage_vals, cf, ct, bool(exclude_admin), _code_stage).subquery()
        rep = select(rq.c.bc).where(rq.c.bc.isnot(None)).group_by(rq.c.bc).having(func.count() > 1).subquery()
        repeat_tags = (await db.execute(select(func.count()).select_from(rep))).scalar() or 0
    else:
        from collections import Counter
        _bc = Counter(it["barcode"] for it in items if it.get("barcode") and it["barcode"] != "—")
        repeat_tags = sum(1 for n in _bc.values() if n > 1)

    # Distinct engineers for the filter dropdown.
    #
    # Previously admin-only, which left an attendance-group manager — who can
    # see every member's rows — with no way to narrow to one of them. Admin
    # still draws from every work order; everyone else draws from the rows they
    # are allowed to see, so the dropdown can never widen someone's visibility
    # beyond what the row filter above already permits.
    engineers = []
    if is_admin:
        eng_rows = (await db.execute(
            select(WorkOrder.assigned_username, WorkOrder.assigned_name)
            .where(WorkOrder.assigned_username.isnot(None))
            .distinct()
        )).all()
    else:
        # Every engineer this user can see (2026-11-02) — not just the loaded
        # rows: after filtering by one engineer the rows held only that one,
        # so the dropdown (shown only with 2+ names) disappeared until Reset.
        eng_rows = (await db.execute(
            select(WorkOrder.assigned_username, WorkOrder.assigned_name)
            .where(WorkOrder.assigned_username.in_(visible_usernames))
            .distinct()
        )).all()
    # Current Full Names (2026-10-30), same as the table, so a renamed
    # engineer is listed once under the new name.
    _cur = dict((await db.execute(select(User.username, User.full_name).where(
        User.username.in_({u for u, _n in eng_rows if u})))).all()) if eng_rows else {}
    seen = set()
    for uname, name in eng_rows:
        if uname and uname not in seen:
            seen.add(uname)
            engineers.append((uname, (_cur.get(uname) or "").strip() or name or uname))
    engineers.sort(key=lambda kv: kv[1].lower())

    # "Stage" filter (renamed from "Cosmetic Stage") now offers every
    # DeviceStage, not just the cosmetic-line subset — it filters against
    # Asset History's From value (stage_value above), which can be any stage
    # a tag has ever moved off of, not only a cosmetic one.
    # Only stages a WorkID can show under (2026-10-28): no work is assigned
    # at GRN, IQC, Returned, Scrap, Scrap for Sale or On Rent, so those
    # choices always came back empty. Ready to Sale stays — WorkIDs left open
    # when a tag moved on show there.
    _no_workid = {"grn", "iqc", "returned", "scrapped", "scrap_for_sale", "on_rent"}
    cosmetic_stage_choices = [(s.value, STAGE_LABELS.get(s, s.value)) for s in DROPDOWN_STAGES
                              if s.value not in _no_workid]
    cosmetic_stage_choices.append((PSIQC_STAGE, PSIQC_LABEL))      # Pre-Sale IQC (2026-10-29)

    # Dashboard view removed (2026-12-08, Pankaj): the page shows the Data view only,
    # so the Option C dashboard (services/workid_dash.py) is no longer built here.
    dash_kpis, dash_widgets = [], []
    return templates.TemplateResponse("workid_status/list.html", {
        "request": request, "current_user": current_user,
        "dash_kpis": dash_kpis, "dash_widgets": dash_widgets,
        "items": items, "rows_json": _rows_json(items),
        "engineers": engineers, "is_admin": is_admin,
        "tile_counts": tile_counts, "cosmetic_stage_choices": cosmetic_stage_choices,
        "stage_tiles": stage_tiles, "stage_groups": STAGE_GROUPS + [RETURNED_GROUP],
        # One members list (present in the range) for the cards' Team and the
        # Team Productivity export (2026-11-22).
        "w_range": _w_range,   # Team Productivity export (2026-11-27)
        "stage_members": (_sm := await _stage_members(
            db, (_w_range[0].date() if _w_range else app_now().date()),
            (_w_range[1].date() if _w_range and _w_range[1].year < 2999 else app_now().date()),
            entities=_user_entities(current_user))),
        "stage_people": {g: len(m) for g, m in _sm.items()},
        # Card team line (2026-12-01, Pankaj): Attendance / Worked / Total —
        # present members, members who worked on that stage's WorkIDs in the
        # range, all members; all limited to the logged-in user's Entities.
        "stage_team": await _stage_team(db, _w_range, items, _sm, current_user),
        "ready_pass_count": ready_pass_count,
        "psiqc": await _psiqc_tile_counts(
            db, _w_range, None if is_admin else (set(await managed_usernames(db, current_user.username))
                                                 | {current_user.username})),
        "f_workid": workid, "f_tag": tag, "f_engineer": engineer,
        "f_completed_from": completed_from, "f_completed_to": completed_to,
        "f_work_from": work_from, "f_work_to": work_to,
        # More than one day selected: cards hide Pending / Started (2026-11-22).
        "multi_day": bool(wf and wt and wf.date() != wt.date()),
        # Started's date window, for the page's live recount (2026-11-22).
        "start_window": [d.strftime("%Y%m%d") for d in _day_range(_w_range)],
        "f_cosmetic_stage": cosmetic_stage, "f_exclude_admin": exclude_admin,
        "f_show_reassigned": show_reassigned,
        "f_scrap_type": scrap_type,
        "highlight": highlight,
        "main_truncated": main_truncated, "main_total": main_total,
        "repeat_tags": repeat_tags,
        "main_cap": MAIN_ROW_CAP,
    })


@router.get("/workid-status/export")
async def workid_status_export(request: Request, db: AsyncSession = Depends(get_db),
                               current_user: User = Depends(get_current_user),
                               workid: str = Query(default=""),
                               tag: str = Query(default=""),
                               engineer: str = Query(default=""),
                               completed_from: str = Query(default=""),
                               completed_to: str = Query(default=""),
                               work_from: str = Query(default=""),
                               work_to: str = Query(default=""),
                               cosmetic_stage: str = Query(default=""),
                               exclude_admin: str = Query(default=""),
                               show_reassigned: str = Query(default=""),
                               scrap_type: str = Query(default="all")):
    """Excel workbook of exactly the rows the page is showing (2026-10-27;
    was a single CSV): Tag Summary (the former CSV columns, one row per
    WorkID), Stage Summary and Staff Summary.

    Delegates to the page handler rather than repeating its query, so the
    export cannot drift from the table — including the row-visibility rules,
    which are the part that would be damaging to get wrong: a non-admin must
    not be able to export rows the page would not show them.
    """
    import io as _io
    from datetime import date as _date
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    # row_cap=None: every matching WorkID, not only the 3,000 the page table
    # loads (2026-10-27), so the summary sheets agree with the tiles.
    page = await _workid_status_page(request=request, db=db, current_user=current_user,
                                     workid=workid, tag=tag, engineer=engineer,
                                     completed_from=completed_from, completed_to=completed_to,
                                     work_from=work_from, work_to=work_to,
                                     cosmetic_stage=cosmetic_stage, exclude_admin=exclude_admin,
                                     # Reassigned WorkIDs are listed only here, in the
                                     # Team Productivity export (2026-11-22, Pankaj).
                                     show_reassigned="1", scrap_type=scrap_type,
                                     highlight="", row_cap=None)
    items = page.context["items"]
    # Cosmetic Pass / Fail = the moves out of Cosmetic in the Work Date range
    # (2026-11-02), the same numbers as the page's Cosmetic tile; per engineer
    # credited to the engineer of the tag's last Cosmetic WorkID. None when no
    # Work Date range is set (old rule).
    _cos = (page.context.get("stage_tiles") or {}).get("cosmetic") or {}
    cos_moves = _cos if "by_mover" in _cos else None
    if cos_moves is not None:
        _unames = [u for u in cos_moves["by_mover"] if u and u != "—"]
        _disp = dict((await db.execute(select(User.username, User.full_name)
                                       .where(User.username.in_(_unames)))).all()) if _unames else {}
        cos_by_eng: dict = {}
        for u, v in cos_moves["by_mover"].items():
            k = (_disp.get(u) or "").strip() or u
            if (k or "").strip() in ("", "—"):
                k = "Not picked"
            b = cos_by_eng.setdefault(k, {"pass": 0, "fail": 0})
            b["pass"] += v["pass"]
            b["fail"] += v["fail"]

    # Cosmetic (2026-12-11, Pankaj): exactly the card's tags — each Fail (a
    # tag sent back to L1/L2 / L3/L4) and each Pass (its latest pass move) —
    # dated by the MOVE (not the WorkID's completed date) and credited to the
    # engineer of the tag's last Cosmetic WorkID. A WorkID shows one verdict;
    # a second one (failed, then passed on the same WorkID) or a tag with no
    # Cosmetic WorkID gets its own row. Was keyed by WorkID only, so a fail
    # and a later pass on one WorkID lost the fail, and the day was the
    # WorkID's completed date, so fails landed on other days or nowhere.
    _pc = _cos.get("pass_credit")
    cos_mode = _pc is not None or cos_moves is not None
    cos_counted = ([(d, "fail", w, a, wid) for d, a, w, wid in (_cos.get("fail_credit") or [])]
                   + [(d, "pass", w, a, wid) for d, a, w, wid in (_pc or [])])
    _cos_row: dict = {}        # item index -> (verdict, moved_at)
    cos_extra: list = []
    _first_idx: dict = {}
    for _i, _it in enumerate(items):
        if (_stage_group(_it.get("stage_value")) == "cosmetic" and not _it.get("reassigned_at")
                and _it.get("work_id")):
            _first_idx.setdefault(_it["work_id"], _i)
    for _e in sorted(cos_counted, key=lambda e: e[3] or datetime.min):
        _ix = _first_idx.get(_e[4]) if _e[4] else None
        if _ix is not None and _ix not in _cos_row:
            _cos_row[_ix] = (_e[1], _e[3])
        else:
            cos_extra.append(_e)
    # WorkIDs each card counted (2026-12-04): work_id -> pass / fail. The
    # Stage / Staff Summary count only these, so they add up to the cards
    # (a tag once per day per card; extra WorkIDs of the same visit — a
    # double-click, an old leftover closed later — are listed, not counted).
    _tiles = page.context.get("stage_tiles") or {}
    card_counted = {}
    for _g, _t in _tiles.items():
        if _g != "cosmetic" and isinstance(_t, dict):
            for _w, _v in (_t.get("counted") or {}).items():
                card_counted[(_g, _w)] = _v
    _code_stage = _build_code_stage()

    def _cos_result(it, idx=None):
        if _stage_group(it.get("stage_value")) != "cosmetic":
            return ""
        if cos_mode:
            return {"pass": "Pass", "fail": "Fail"}.get((_cos_row.get(idx) or ("",))[0], "")
        return {"pass": "Pass", "fail": "Fail"}.get(it.get("qc_result") or "", "")

    hdr_font = Font(bold=True, color="FFFFFF")
    hdr_fill = PatternFill("solid", fgColor="0E3A7A")
    bold = Font(bold=True)

    def _sheet(ws, header, rows, total_row=None):
        ws.append(header)
        for c in ws[1]:
            c.font, c.fill = hdr_font, hdr_fill
            c.alignment = Alignment(vertical="center")
        for r in rows:
            ws.append(r)
        if total_row:
            ws.append(total_row)
            for c in ws[ws.max_row]:
                c.font = bold
        ws.freeze_panes = "A2"
        for i, col in enumerate(ws.iter_cols(min_row=1, max_row=min(ws.max_row, 500)), start=1):
            width = max((len(str(c.value)) for c in col if c.value is not None), default=8)
            ws.column_dimensions[get_column_letter(i)].width = min(max(width + 2, 10), 60)

    def _status(it):
        if it.get("reassigned_at"):
            return "Reassigned"
        if it.get("scrap"):
            return "Scrap"          # closed by an L3/L4 scrap decision — apart from Completed
        return "Completed" if _count_status(it) == "completed" else "Open"

    def _card_verdict(it, idx=None):
        """Pass / Fail when this WorkID is one the stage card counted (the
        Stage / Staff Summary add these up), else blank (2026-12-04)."""
        if it.get("reassigned_at"):
            return ""
        sv = it.get("stage_value")
        g = _stage_group(sv)
        if sv == "rma":         # Returned card: Completed / Scrap
            return "Fail" if it.get("scrap") else ("Pass" if _count_status(it) == "completed" else "")
        if g == "cosmetic":
            return _cos_result(it, idx)
        return {"pass": "Pass", "fail": "Fail"}.get(card_counted.get((g, it.get("work_id"))) or "", "")

    def _cos_day(idx):
        return (_cos_row.get(idx) or (None, None))[1]

    def _counted_text(it, idx=None):
        """Counted in Card (2026-12-16, Pankaj): only Pass / Fail / No.
        Status says why a row is No."""
        return _card_verdict(it, idx) or "No"

    def _status_text(it, idx=None):
        """One word, and it agrees with Counted in Card (2026-12-16): a
        Completed row the card did not count is a Repeat (same tag already
        counted once on that card)."""
        # Waiting rows name the stage they wait at (2026-12-18, Pankaj), e.g.
        # "Not picked - Stress Test", so the reason is clear in Tags of Stages
        # (which has no Stage column).
        _at = f" - {it.get('stage_label')}" if it.get("stage_label") else ""
        if it.get("waiting"):
            return "Not picked" + _at
        if it.get("reassigned_at"):
            return "Reassigned"
        if it.get("scrap"):
            return "Scrap"
        if idx in _cos_row:         # left Cosmetic in the dates, even if the WorkID closed later (2026-12-26)
            return _card_verdict(it, idx)
        if _count_status(it) != "completed":
            return "Open" + _at
        v = _card_verdict(it, idx)
        if v:
            return v                                     # Pass / Fail = counted on the card
        # Cosmetic steps (Received, Cleaning, Putty, Painting ...) are done
        # work, not repeats: the Cosmetic card counts a tag once per visit,
        # at its last step (2026-12-18, Pankaj).
        if _stage_group(it.get("stage_value")) == "cosmetic":
            return "Step done"
        return "Repeat"

    wb = Workbook()
    # Sheets (2026-12-01, Pankaj): All Tags with Repeats (every WorkID, a tag
    # once per stage visit), Pending on Stage (the tags behind each card's
    # Pending), Tag Summary (each tag once), Stage Summary, Staff Summary.
    ws = wb.active
    ws.title = "All Tags"                       # was "All Tags with Repeats" (2026-12-16, Pankaj)
    ws_tags = wb.create_sheet("Tags of Stages")  # was "Tag Summary" (2026-12-16, Pankaj)
    tag_rows = []
    _cnt_at: dict = {}          # id(row) -> the day it counts on (Cosmetic: the move)
    _row_user: dict = {}        # id(row) -> engineer username (Staff Summary key, 2026-12-14)
    for _ix, it in enumerate(items):
        tag_rows.append([
            it.get("barcode") or "",
            it.get("lot_number") or "",
            it.get("brand") or "",
            it.get("model") or "",
            it.get("engineer") or "",
            it.get("stage_label") or "",
            it.get("moved_at"),
            it.get("assigned_date"),
            # A reassigned WorkID has no Completed Date: "Reassigned" (2026-11-22).
            # Cosmetic Pass / Fail: the day the tag left Cosmetic (2026-12-26, Pankaj),
            # the day it counts on, never the earlier day the work finished.
            "Reassigned" if it.get("reassigned_at") else (_cos_day(_ix) or it.get("completed_at")),
            _status_text(it, _ix),   # Status = one word (2026-12-16, Pankaj)
            it.get("scrap") or it.get("scrap_later") or "",   # a later scrap decision still shows (2026-12-07)
            # Stress Result / Final QC Result (2026-10-28): each filled only on
            # its own stage's completed rows.
            ({"pass": "Pass", "fail": "Fail"}.get(it.get("qc_result") or "", "")
             if _stage_group(it.get("stage_value")) == "stress" else ""),
            ({"pass": "Pass", "fail": "Fail"}.get(it.get("qc_result") or "", "")
             if _stage_group(it.get("stage_value")) == "final_qc" else ""),
            _cos_result(it, _ix),
            "Yes" if it.get("pna") else "No",
            it.get("pna_history_text") or "",
            _counted_text(it, _ix),
            (((it.get("reassigned_to") or "") + " on " + it["reassigned_at"].strftime("%d-%m-%Y %H:%M")).strip()
             if it.get("reassigned_at") else ""),
            it.get("grn_number") or "",            # [18] GRN Number — shown after Lot Number (2026-12-22)
        ])
        if it.get("engineer_username"):
            _row_user[id(tag_rows[-1])] = it["engineer_username"]
        if _ix in _cos_row and _cos_row[_ix][1]:
            _cnt_at[id(tag_rows[-1])] = _cos_row[_ix][1]
    # Cosmetic verdicts not on a row above (2026-12-11): the WorkID closed
    # before the dates, a second verdict on the same WorkID, or no Cosmetic
    # WorkID at all — one row each, dated by the move.
    if cos_extra:
        from models.lot import Lot as _Lot
        _wids = list({e[4] for e in cos_extra if e[4]})
        _wo_by = {}
        if _wids:
            _wo_by = {wo.work_id: wo for wo in (await db.execute(
                select(WorkOrder).where(WorkOrder.work_id.in_(_wids)))).scalars().all()}
        _devs = {d.id: (d, ln) for d, ln in (await db.execute(
            select(Device, _Lot.lot_number).outerjoin(_Lot, Device.lot_id == _Lot.id)
            .where(Device.id.in_(list({e[0] for e in cos_extra}))))).all()}
        _mn = {}
        _un = {e[2] for e in cos_extra if e[2]}
        if _un:
            _mn = dict((await db.execute(select(User.username, User.full_name)
                                         .where(User.username.in_(_un)))).all())
        for did, v, who, at, wid in cos_extra:
            d, ln = _devs.get(did, (None, None))
            wo = _wo_by.get(wid) if wid else None
            st = _code_stage.get(wo.stage) if wo else None
            V = {"pass": "Pass", "fail": "Fail"}[v]
            tag_rows.append([
                (d.barcode if d else "") or (wo.barcode if wo else "") or "", ln or "",
                (d.brand if d else "") or "", ((d.model or d.brand) if d else "") or "",
                (_mn.get(who) or "").strip() or who or "",
                (STAGE_LABELS.get(st, getattr(st, "value", wo.stage or "")) if st else (wo.stage or ""))
                if wo else "Cosmetic (no WorkID)",
                at, (wo.assigned_at or wo.created_at) if wo else None, at,   # Completed = the day of the move (2026-12-26)
                V,   # Status = Pass / Fail like every counted row (2026-12-16)
                "", "", "", V, "No", "", V, "",
                (d.grn_number if d else "") or "",
            ])
            if at:
                _cnt_at[id(tag_rows[-1])] = at
            if who and who != "—":
                _row_user[id(tag_rows[-1])] = who
    _all_hdr = ["Tag Number", "Lot Number", "Make", "Model", "Engineer Name", "Stage",
                "Movement Date", "Start Date", "Completed Date", "Status", "Scrap", "Stress Result", "Final QC Result", "Cosmetic Result", "PNA",
                "PNA History", "Counted in Card", "Reassigned To", "GRN Number"]
    # One Status column (2026-12-16, Pankaj): Pass / Fail (counted on the card),
    # Repeat, Open, Reassigned, Not picked, Scrap. "Counted in Card" (index 16)
    # stays inside for the summaries but is not written to the sheet.
    # Column order on the sheet (2026-12-22, Pankaj: GRN Number after Lot
    # Number). Index 16 "Counted in Card" stays inside for the summaries.
    _all_order = [0, 1, 18] + list(range(2, 16)) + [17]
    _sheet(ws, [_all_hdr[i] for i in _all_order], [[r[i] for i in _all_order] for r in tag_rows])
    for row in ws.iter_rows(min_row=2, min_col=8, max_col=10):
        for c in row:
            c.number_format = "yyyy-mm-dd hh:mm"
    _label_grp_ts = {}
    for it in items:
        _label_grp_ts.setdefault(it.get("stage_label") or "", "returned" if it.get("stage_value") == "rma"
                                 else _stage_group(it.get("stage_value")))
    # Tag Summary: each Tag Number once — its latest row (by Movement Date),
    # a reassigned row only when the tag has nothing else (2026-11-22).
    _one = {}
    for r in tag_rows:
        k = r[0] or ""
        rank = (not str(r[9]).startswith("Reassigned"), r[6] or datetime.min)
        if k not in _one or rank >= _one[k][0]:
            _one[k] = (rank, r)
    # Per-card result columns (2026-12-04, Pankaj): each tag's counted
    # result on every card it went through, whatever stage it is at now —
    # filter e.g. Stress = Pass to get the Stress card's Pass.
    _cards = [(key, lbl) for key, lbl, *_ in STAGE_GROUPS] + [("returned", "Returned")]
    _per_tag: dict = {}
    for r in tag_rows:
        v = r[16] if len(r) > 16 else ""
        if v not in ("Pass", "Fail") or str(r[9] or "").startswith("Reassigned"):
            continue
        g = _label_grp_ts.get(r[5] or "") or ("cosmetic" if r[13] else "other")
        _per_tag.setdefault(r[0] or "", {}).setdefault(g, set()).add(v)

    # Cosmetic Pass and Fail are separate columns (2026-12-04, Pankaj): the
    # card counts them apart — a tag sent back from Cosmetic and passed
    # later sits in both.
    # One Cosmetic column again (2026-12-11, Pankaj): Pass, Fail or
    # "Pass & Fail" (sent back, passed later), like every other card.
    _cols = [(k, None, lbl) for k, lbl in _cards]

    def _card_cols(tagno):
        got = _per_tag.get(tagno or "", {})
        out = []
        for k, only, _lbl in _cols:
            vals = got.get(k, set())
            if only:
                out.append(only if only in vals else "")
            else:
                out.append(" & ".join(sorted(vals, reverse=True)))
        return out
    # The old Stress / Final QC / Cosmetic Result columns are left out of
    # Tag Summary (2026-12-04, Pankaj): they only showed the result of the
    # tag's latest stage and were read as the card counts. The per-card
    # columns replace them (All Tags with Repeats keeps them).
    # Stage (column F, the tag's current stage) left out too (2026-12-05, Pankaj):
    # it was filtered instead of the per-card columns and gave other counts.
    _keep = [0, 1, 18, 2, 3, 4] + list(range(6, 10)) + [17, 10] + [14, 15]   # GRN after Lot (2026-12-22)   # Reassigned To after Status (2026-12-16)
    _hdr = _all_hdr
    _sheet(ws_tags, [_hdr[i] for i in _keep] + [lbl for _k, _o, lbl in _cols],
           [[v[1][i] for i in _keep] + _card_cols(v[1][0]) for v in
            sorted(_one.values(), key=lambda v: v[0][1], reverse=True)])
    for row in ws_tags.iter_rows(min_row=2, min_col=7, max_col=9):
        for c in row:
            c.number_format = "yyyy-mm-dd hh:mm"

    # ── Pending on Stage (2026-12-01, Pankaj): every tag counted in a card's
    # Pending — sitting on that stage on the last date, whenever it arrived
    # (the sheets above only hold WorkIDs active in the dates picked).
    # "Pending on Stage" sheet removed (2026-12-04, Pankaj).

    # Attendance (2026-11-22, Pankaj): the same members as the cards' Team —
    # each stage's members who marked attendance in the selected date / range.
    _members = page.context.get("stage_members") or {}
    _all_members = {}
    for _m in _members.values():
        _all_members.update(_m)
    _eng_user = {}
    for it in items:
        if it.get("engineer") and it.get("engineer_username"):
            _eng_user.setdefault(it["engineer"], it["engineer_username"])
    _member_names = set(_all_members.values())

    def _attended(eng):
        return "Yes" if (_eng_user.get(eng) in _all_members or (eng or "").strip() in _member_names) else "No"

    # ── Stage Summary / Staff Summary (2026-11-27, Pankaj) — per Date Completed:
    #   Passed / Failed: Stress, Final QC, Cosmetic = their Pass / Fail
    #   results; L1/L2, L3/L4, Returned (RMA Devices) = Completed / Scrap.
    #   Staff Attendance = the stage's members present that day (as the cards'
    #   Team); Avg Per Person = Passed Quantity / Staff Attendance.
    # Built from the All Tags with Repeats rows, so they add up to that sheet.
    _glabel = {key: lbl for key, lbl, *_ in STAGE_GROUPS}
    _glabel.update({"returned": "Returned", "other": "Other"})
    _gorder = [key for key, *_ in STAGE_GROUPS] + ["returned", "other"]

    def _grp(sv):
        return "returned" if sv == "rma" else _stage_group(sv)
    _label_grp = {}
    for it in items:
        _label_grp.setdefault(it.get("stage_label") or "", _grp(it.get("stage_value")))

    def _result(r):
        status = str(r[9] or "")
        if status.startswith("Reassigned"):
            return None
        g = _label_grp.get(r[5] or "") or ("cosmetic" if r[13] else "other")
        # Only the WorkIDs the cards counted (2026-12-04) — "Counted in Card".
        res = r[16] if len(r) > 16 else ""
        if res not in ("Pass", "Fail"):
            return None
        when = _cnt_at.get(id(r)) or (r[8] if isinstance(r[8], datetime) else r[6])
        return g, (when.date() if isinstance(when, datetime) else None), res == "Pass"

    # Stage Summary = the cards (a tag once per stage for the dates).
    # Staff Summary (2026-12-11, Pankaj) = the same rows, credited to the
    # engineer who gave the tag its final result on that stage — so over a date
    # range it adds up to the Stage and Tag Summary (repeat visits and earlier
    # failed attempts are no longer counted again). Was: every finished visit.
    by_staff, by_stage = {}, {}
    for r in tag_rows:
        res = _result(r)
        if not res:
            continue
        g, day, ok = res
        b = by_stage.setdefault((g, day), [0, 0])
        b[0 if ok else 1] += 1
        # Keyed by username (2026-12-14): two staff with the same full name
        # were added together as one person.
        e = by_staff.setdefault((_row_user.get(id(r)) or r[4] or "—", g, day), [0, 0, r[4] or "—"])
        e[0 if ok else 1] += 1
    _names_by: dict = {}
    for (k, _g, _d), v in by_staff.items():
        _names_by.setdefault(v[2], set()).add(k)

    def _staff_label(k, name):
        # Same full name on two logins: add the username so the rows can be told apart.
        return f"{name} ({k})" if len(_names_by.get(name, ())) > 1 and k != name else name

    # Staff present per stage per day (one day at a time, at most a year).
    # Days: the Work Date range (today when none), plus any day with results.
    _lo, _hi = _day_range(page.context.get("w_range"))
    _days = []
    d = _lo.date()
    while d <= _hi.date() and len(_days) < 366:
        _days.append(d)
        d += timedelta(days=1)
    _days = sorted(set(_days) | {k[1] for k in by_stage if k[1]})[-366:]
    att = {}
    for d in _days:
        for g, m in (await _stage_members(db, d, d, entities=_user_entities(current_user))).items():
            if m:
                att[(g, d)] = len(m)
                by_stage.setdefault((g, d), [0, 0])

    def _per(p, n):
        return round(p / n, 1) if n else ""

    stage_rows = [[_glabel.get(g, g), att.get((g, d), 0), d, v[0], v[1], _per(v[0], att.get((g, d), 0))]
                  for (g, d), v in sorted(by_stage.items(), key=lambda kv: (
                      _gorder.index(kv[0][0]) if kv[0][0] in _gorder else 99, kv[0][1] or _date.min))]
    _tp, _tf, _ta = (sum(r[3] for r in stage_rows), sum(r[4] for r in stage_rows), sum(r[1] for r in stage_rows))
    _sheet(wb.create_sheet("Stage Summary"),
           ["Stage", "Staff Attendance", "Date Completed", "Passed Quantity", "Failed Quantity", "Avg Per Person"],
           stage_rows, ["Total", _ta, "", _tp, _tf, _per(_tp, _ta)])

    # Total Quantity = Passed + Failed (2026-12-04, Pankaj)
    staff_rows = [[_staff_label(eng, v[2]), _glabel.get(g, g), d, v[0], v[1], v[0] + v[1]]
                  for (eng, g, d), v in sorted(by_staff.items(), key=lambda kv: (
                      _staff_label(kv[0][0], kv[1][2]).lower(), _gorder.index(kv[0][1]) if kv[0][1] in _gorder else 99,
                      kv[0][2] or _date.min))]
    _sheet(wb.create_sheet("Staff Summary"),
           ["Engineer", "Stage", "Date Completed", "Passed Quantity", "Failed Quantity", "Total Quantity"],
           staff_rows, ["Total", "", "", sum(r[3] for r in staff_rows), sum(r[4] for r in staff_rows),
                        sum(r[5] for r in staff_rows)])
    for _ws in (wb["Stage Summary"], wb["Staff Summary"]):
        for row in _ws.iter_rows(min_row=2, min_col=3 if _ws.title == "Staff Summary" else 3, max_col=3):
            for c in row:
                c.number_format = "yyyy-mm-dd"   # real date cells: Excel filter groups Year > Month > Day

    out = _io.BytesIO()
    # Sheet order (2026-12-16, Pankaj): All Tags, Staff Summary, Tags of
    # Stages, Stage Summary, then anything else.
    _order = ["All Tags", "Staff Summary", "Tags of Stages", "Stage Summary"]
    wb._sheets.sort(key=lambda w: _order.index(w.title) if w.title in _order else len(_order))
    wb.active = 0
    # Date columns fit their dates (2026-12-16, Pankaj): yyyy-mm-dd = 10 chars.
    for _w in wb.worksheets:
        for _c in _w[1]:
            if _c.value in ("Movement Date", "Start Date", "Completed Date", "Date Completed"):
                _w.column_dimensions[get_column_letter(_c.column)].width = 13
                for _row in _w.iter_rows(min_row=2, min_col=_c.column, max_col=_c.column):
                    for _x in _row:
                        if isinstance(_x.value, datetime):
                            _x.value = _x.value.date()       # date only, no time (2026-12-16, Pankaj)
                            _x.number_format = "yyyy-mm-dd"
    await asyncio.to_thread(wb.save, out)   # off the event loop (2026-12-14)
    fname = f"team_productivity_{_date.today().isoformat()}.xlsx"
    return Response(
        content=out.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'})


async def _pending_sheet(db, ws, w_range, tag, _sheet) -> None:
    """Fills the export's "Pending on Stage" sheet: the same tags as each
    card's Pending (_page_pending_rows, Returned from _returned_card), with
    when each arrived on its stage and its open WorkID, if any."""
    from models.lot import Lot as _Lot
    hi = _day_range(w_range)[1]
    tag_ids = None
    if (tag or "").strip():
        tag_ids = (await db.execute(select(Device.id).where(
            Device.barcode.ilike(f"%{tag.strip()}%")))).scalars().all()
    rows = await _page_pending_rows(db, hi, tag_ids)
    ret = (await _returned_card(db, w_range, [], want_ids=True)).get("_pending_ids") or set()
    if tag_ids is not None:
        ret &= set(tag_ids)
    rows += [("returned", d, "rma") for d in ret]
    ids = list({d for _g, d, _v in rows})
    dev, arrived, wo_by = {}, {}, {}
    for c in _chunks(ids):
        for d, ln in (await db.execute(select(Device, _Lot.lot_number)
                                       .outerjoin(_Lot, Device.lot_id == _Lot.id)
                                       .where(Device.id.in_(c)))).all():
            dev[d.id] = (d, ln)
        for did, to, at in (await db.execute(
                select(StageMovement.device_id, StageMovement.to_stage, func.max(StageMovement.moved_at))
                .where(StageMovement.device_id.in_(c), StageMovement.moved_at <= hi)
                .group_by(StageMovement.device_id, StageMovement.to_stage))).all():
            arrived[(did, _sv(to))] = at
        for wo in (await db.execute(
                select(WorkOrder).where(WorkOrder.device_id.in_(c),
                                        WorkOrder.status.in_(["pending", "in_progress"]))
                .order_by(WorkOrder.created_at))).scalars().all():
            wo_by[wo.device_id] = wo            # latest open WorkID wins
    unames = {w.assigned_username for w in wo_by.values() if w.assigned_username}
    names = dict((await db.execute(select(User.username, User.full_name)
                                   .where(User.username.in_(unames)))).all()) if unames else {}
    glabel = {key: lbl for key, lbl, *_ in STAGE_GROUPS}
    glabel["returned"] = "Returned"
    order = [key for key, *_ in STAGE_GROUPS] + ["returned"]
    out = []
    for g, did, v in rows:
        d, ln = dev.get(did, (None, None))
        if d is None:
            continue
        at = arrived.get((did, v))
        st_enum = next((s for s in DeviceStage if s.value == v), None)
        wo = wo_by.get(did)
        who = (names.get(wo.assigned_username) or wo.assigned_name or wo.assigned_username) if wo and wo.assigned_username else ""
        out.append([glabel.get(g, g), d.barcode, ln or "", d.brand or "", d.model or "",
                    STAGE_LABELS.get(st_enum, v) if st_enum else v, at,
                    (hi.date() - at.date()).days if at else "",
                    wo.work_id if wo else "", who or "Not picked",
                    "Started" if (wo and (wo.status == "in_progress" or wo.assigned_username)) else "Waiting (not picked)"])
    out.sort(key=lambda r: (order.index(next((k for k, l in glabel.items() if l == r[0]), "returned")),
                            r[6] or datetime.max))
    _sheet(ws, ["Card", "Tag Number", "Lot Number", "Make", "Model", "Stage", "Arrived On Stage",
                "Days Waiting", "WorkID", "Engineer Name", "Status"], out)
    for row in ws.iter_rows(min_row=2, min_col=7, max_col=7):
        for c in row:
            c.number_format = "yyyy-mm-dd hh:mm"


async def _refurb_windows(db, anchor_by_dev: dict) -> dict:
    """{device_id: (after, until)} — one refurbishment around `anchor` (a
    pass date, 2026-11-05, Pankaj): after the tag's last Sale before it, up
    to its next Sale after it. Never sold before -> after = None (all parts
    from the start); not sold since -> until = None."""
    ids = list(anchor_by_dev)
    sold_by_dev: dict = {}
    for i in range(0, len(ids), 10000):
        for did, at in (await db.execute(select(StageMovement.device_id, StageMovement.moved_at)
                                         .where(StageMovement.device_id.in_(ids[i:i + 10000]),
                                                StageMovement.to_stage == DeviceStage.sold,
                                                StageMovement.moved_at.isnot(None)))).all():
            sold_by_dev.setdefault(did, []).append(at)
    out = {}
    for did, at in anchor_by_dev.items():
        sales = sorted(sold_by_dev.get(did, []))
        before = [x for x in sales if at and x < at]
        after = [x for x in sales if at and x >= at]
        out[did] = (before[-1] if before else None, after[0] if after else None)
    return out


@router.get("/workid-status/repair-summary")
async def workid_status_repair_summary(request: Request, db: AsyncSession = Depends(get_db),
                                       current_user: User = Depends(get_current_user),
                                       workid: str = Query(default=""),
                                       tag: str = Query(default=""),
                                       engineer: str = Query(default=""),
                                       completed_from: str = Query(default=""),
                                       completed_to: str = Query(default=""),
                                       work_from: str = Query(default=""),
                                       work_to: str = Query(default=""),
                                       cosmetic_stage: str = Query(default=""),
                                       exclude_admin: str = Query(default=""),
                                       show_reassigned: str = Query(default=""),
                                       scrap_type: str = Query(default="all")):
    """WorkID Status -> "Repair Summary" (2026-10-29): the tags that MOVED
    into Ready for Sale from production between the page's Work Date
    From/To — the team's output for the period. Any production stage counts
    (Final QC / Pass Hold, and also cosmetic stages, L1, QC Check … that
    were bulk-moved straight to Ready for Sale — chosen by Pankaj, it
    matches the offline record); NOT counted: Stock In (stock uploads),
    Ready for Sale -> Ready for Sale re-moves, and returns from Sold.
    Counted by the movement, so a tag sold (or returned) afterwards is still
    in; a tag that passed twice in the range is one row with Times Passed =
    2 and Moved From = the stage of its latest pass. Each tag's parts =
    the parts of THIS refurbishment (2026-11-05: verified after its last
    Sale before that move, up to its next Sale; never sold -> all parts),
    plus Labour / Packing / Freight.

    Engineer / WorkID / Tag search narrow it to tags that have such a WorkID;
    a non-admin only ever gets tags from WorkIDs the page would show them."""
    from routers.spare_parts import _parts_consumption_rows, build_repair_summary_xlsx
    from services.audit_engine import audit

    ready_pass = await _ready_pass_map(db, current_user, work_from=work_from or completed_from,
                                       work_to=work_to or completed_to,
                                       workid=workid, tag=tag, engineer=engineer)

    barcodes = {}
    ids = list(ready_pass)
    for i in range(0, len(ids), 10000):
        for did, bc in (await db.execute(select(Device.id, Device.barcode)
                                          .where(Device.id.in_(ids[i:i + 10000])))).all():
            barcodes[did] = bc or ""
    order = sorted(barcodes, key=lambda d: barcodes[d])
    # Parts (2026-11-05, Pankaj): this refurbishment's only — same rule as
    # Final QC Pass, around the tag's latest move to Ready for Sale.
    windows = await _refurb_windows(db, {d: ready_pass[d][0] for d in order})
    parts_by_device: dict = {}
    for r in await _parts_consumption_rows(db, device_windows=windows):
        parts_by_device.setdefault(r["device_id"], []).append(r)
    from utils.price_export import can_export_prices
    data = await build_repair_summary_xlsx(db, order, parts_by_device, ready_pass=ready_pass,
                                           include_prices=can_export_prices(current_user, "workid_status"))
    await audit(db, user=current_user, action="EXPORT_REPAIR_SUMMARY", table_name="stage_movements",
                record_id=f"{len(order)} tags",
                new_value={"tags": len(order), "from": "workid_status", "passed_from": work_from,
                           "passed_to": work_to}, request=request)
    await db.commit()
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="repair_summary_ready_{app_now().strftime("%Y-%m-%d")}.xlsx"'})


@router.get("/workid-status/final-qc-pass")
async def workid_status_final_qc_pass(request: Request, db: AsyncSession = Depends(get_db),
                                      current_user: User = Depends(get_current_user),
                                      workid: str = Query(default=""),
                                      tag: str = Query(default=""),
                                      engineer: str = Query(default=""),
                                      completed_from: str = Query(default=""),
                                      completed_to: str = Query(default=""),
                                      work_from: str = Query(default=""),
                                      work_to: str = Query(default=""),
                                      cosmetic_stage: str = Query(default=""),
                                      exclude_admin: str = Query(default=""),
                                      show_reassigned: str = Query(default=""),
                                      scrap_type: str = Query(default="all")):
    """WorkID Status -> "Final QC Pass" (2026-11-05, Pankaj): the tags whose
    Final QC WorkID was completed as PASS (moved on to Final QC Pass Hold or
    Ready for Sale) inside the page's Work Date From/To — the same WorkIDs as
    the Final QC tile's Pass number, in the Repair Summary layout. A tag
    passed twice in the range is one row with Times Passed = 2 and "Final QC
    Pass Date" = its latest pass in the range.

    Delegates to the page handler (like Team Productivity) so the filters and
    a non-admin's row visibility are exactly the page's."""
    from routers.spare_parts import _parts_consumption_rows, build_repair_summary_xlsx
    from services.audit_engine import audit
    from utils.price_export import can_export_prices

    page = await _workid_status_page(request=request, db=db, current_user=current_user,
                                     workid=workid, tag=tag, engineer=engineer,
                                     completed_from=completed_from, completed_to=completed_to,
                                     work_from=work_from, work_to=work_to,
                                     cosmetic_stage=cosmetic_stage, exclude_admin=exclude_admin,
                                     show_reassigned=show_reassigned, scrap_type=scrap_type,
                                     highlight="", row_cap=None)
    wf, wt = _parse_date(work_from), _parse_date(work_to)
    # A single Work Date (only From or only To) means that one day (2026-11-22).
    wf, wt = (wf or wt), (wt or wf)
    lo = wf or datetime(1900, 1, 1)
    hi = wt.replace(hour=23, minute=59, second=59) if wt else datetime(2999, 1, 1)
    passes = []
    for it in page.context["items"]:
        if _stage_group(it.get("stage_value")) != "final_qc" or it.get("qc_result") != "pass" or it.get("scrap"):
            continue
        done = it.get("completed_at") or it.get("wo_completed_at")
        if (wf or wt) and not (done and lo <= done <= hi):
            continue
        if it.get("device_id"):
            passes.append((it["device_id"], it.get("wo_completed_at") or done, it.get("engineer") or ""))

    ids = list({d for d, _a, _e in passes})
    mv_by_dev: dict = {}
    for i in range(0, len(ids), 10000):
        for m in (await db.execute(select(StageMovement)
                                   .where(StageMovement.device_id.in_(ids[i:i + 10000]),
                                          StageMovement.from_stage == DeviceStage.final_qc))).scalars().all():
            mv_by_dev.setdefault(m.device_id, []).append(m)
    fqc_rows: dict = {}
    for did, at, eng in passes:
        nxt = _qc_next_stage_py(mv_by_dev.get(did, []), at, "final_qc")
        to_lbl = STAGE_LABELS.get(nxt, _sv(nxt) or "") if nxt is not None else ""
        last, n, lbl, by = fqc_rows.get(did, (None, 0, "", ""))
        if last is None or (at and at > last):
            last, lbl, by = at, to_lbl, eng
        fqc_rows[did] = (last, n + 1, lbl, by)

    barcodes = {}
    for i in range(0, len(ids), 10000):
        for did, bc in (await db.execute(select(Device.id, Device.barcode)
                                          .where(Device.id.in_(ids[i:i + 10000])))).all():
            barcodes[did] = bc or ""
    order = sorted(barcodes, key=lambda d: barcodes[d])
    # Parts (2026-11-05, Pankaj): not by the date filter — the parts of THIS
    # refurbishment: verified after the tag's last Sale before its pass, up
    # to its next Sale after the pass (a later return's repair is the next
    # cycle). Never sold before the pass -> every part from the start.
    windows = await _refurb_windows(db, {d: fqc_rows[d][0] for d in order})
    parts_by_device: dict = {}
    for r in await _parts_consumption_rows(db, device_windows=windows):
        parts_by_device.setdefault(r["device_id"], []).append(r)
    data = await build_repair_summary_xlsx(db, order, parts_by_device, fqc_rows=fqc_rows,
                                           include_prices=can_export_prices(current_user, "workid_status"))
    await audit(db, user=current_user, action="EXPORT_FINAL_QC_PASS", table_name="work_orders",
                record_id=f"{len(order)} tags",
                new_value={"tags": len(order), "passes": len(passes), "from": "workid_status",
                           "work_from": work_from, "work_to": work_to}, request=request)
    await db.commit()
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="final_qc_pass_{app_now().strftime("%Y-%m-%d")}.xlsx"'})


# ── Delete a WorkID (admin only, 2026-10-30) ─────────────────────────────────
@router.post("/workid-status/delete", dependencies=[Depends(verify_csrf)])
async def workid_status_delete(request: Request, work_id: str = Form(""),
                               db: AsyncSession = Depends(get_db),
                               current_user: User = Depends(get_current_user)):
    """Trash icon on the WorkID column (admin only): permanently removes one
    WorkID. Part requests raised under it keep their WorkID text but lose the
    link (work_order_id -> NULL). Audit log written BEFORE the delete — the
    row is gone after commit. Deleting an open WorkID takes the tag off that
    engineer's queue; the confirm prompt says so."""
    from fastapi.responses import JSONResponse
    from sqlalchemy import update as _update
    from models.part_request import PartRequest
    from services.audit_engine import audit
    if getattr(current_user.role, "value", current_user.role) != "admin":
        return JSONResponse({"ok": False, "error": "Only admin can delete a WorkID"}, status_code=403)
    wid = (work_id or "").strip()
    wo = (await db.execute(select(WorkOrder).where(WorkOrder.work_id == wid))).scalars().first() if wid else None
    if wo is None:
        return JSONResponse({"ok": False, "error": f"WorkID {wid or '?'} not found"}, status_code=404)
    unlinked = (await db.execute(
        _update(PartRequest).where(PartRequest.work_order_id == wo.id).values(work_order_id=None)
    )).rowcount or 0
    await audit(db, user=current_user, action="WORKID_DELETED", table_name="work_orders",
                record_id=str(wo.id),
                old_value={"work_id": wo.work_id, "barcode": wo.barcode, "stage": wo.stage,
                           "status": wo.status, "assigned_username": wo.assigned_username,
                           "assigned_name": wo.assigned_name, "created_at": wo.created_at,
                           "assigned_at": wo.assigned_at, "started_at": getattr(wo, "started_at", None),
                           "completed_at": wo.completed_at, "created_by": wo.created_by},
                notes=f"Deleted from WorkID Status; {unlinked} part request(s) unlinked",
                request=request)
    await db.delete(wo)
    await db.commit()
    return JSONResponse({"ok": True, "work_id": wid, "unlinked": unlinked})
