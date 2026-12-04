"""A tag that leaves a stage closes that stage's WorkIDs (2026-12-04, Pankaj).

Data Fixes kept finding WorkIDs left open after their tag had moved on —
Stress WorkIDs (STRS-) still open after the tag left Stress Test, L1/L2
WorkIDs still open on tags already at Ready to Sale. Each was closed by the
page that moved the tag only when that page remembered to; any other path
(an old form, a bulk move, Customise, ...) left them open.

Now, whenever Device.current_stage changes FROM one of the pick stages —
L1/L2, L3/L4, Stress Test, Final QC, RMA Devices — to a stage outside it,
every WorkID of that stage still open at commit is closed then:
the newest completes (as the Data Fix closes them), any older ones close as
reassigned, so one visit counts once.
The page's own Complete / Pass / Fail runs first and closes its WorkID, so
this only catches the leftovers. Done on the attribute + flush (like
services/repair_location.py), so every code path that changes a stage is
covered. L1 <-> L2 is the same stage and closes nothing; Request L3/L4
keeps the L1/L2 WorkID open (the tag returns to it), and a tag leaving
L3/L4 anywhere but back to L1/L2 closes both.
"""
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from models.device import Device
from services.repair_location import _norm_stage


def _stages_to_close(old, new):
    """Pick stages whose open WorkIDs close when a tag moves old -> new."""
    from models.device import DeviceStage
    from services.stage_work_orders import pick_stage_of
    left, to = pick_stage_of(old), pick_stage_of(new)
    if left is None or left == to:
        return ()
    # Request L3/L4 keeps the L1/L2 WorkID open on purpose: the tag comes
    # back to the same L1/L2 visit after L3/L4 (routers/repair.py).
    if left == DeviceStage.l1 and to == DeviceStage.l3:
        return ()
    if left == DeviceStage.l3 and to != DeviceStage.l1:
        return (DeviceStage.l3, DeviceStage.l1)     # not coming back to L1/L2: that visit ends too
    return (left,)


@event.listens_for(Device.current_stage, "set", active_history=True)
def _mark_stage_left(target, value, oldvalue, initiator):
    new, old = _norm_stage(value), _norm_stage(oldvalue)
    if old is None or new == old:
        return
    stages = _stages_to_close(old, new)
    if stages:
        target.__dict__.setdefault("_left_pick_stage", set()).update(stages)


@event.listens_for(Session, "before_flush")
def _collect_left(session, flush_context, instances):
    for o in list(session.new) + list(session.dirty):
        if isinstance(o, Device) and "_left_pick_stage" in o.__dict__:
            stages = o.__dict__.pop("_left_pick_stage")
            if o.id is not None:
                session.info.setdefault("_left_pick_stage", {}).setdefault(o.id, set()).update(stages)


@event.listens_for(Session, "after_soft_rollback")
def _forget_left(session, previous_transaction):
    session.info.pop("_left_pick_stage", None)


@event.listens_for(Session, "before_commit")
def _close_left_stage_work_orders(session):
    """At commit — after the page's own Complete / Reassign has run — so only
    the WorkIDs it left open are closed here."""
    if session.dirty or session.new:
        session.flush()             # commit's own flush comes after this event
    left = session.info.pop("_left_pick_stage", None)
    if not left:
        return
    from models.work_order import WorkOrder
    from services.stage_work_orders import pick_stage_of, stage_clause
    from services.work_order_close import CLOSED_WO_STATUSES
    from utils.timezone import app_now
    now = app_now()
    cur = dict(session.execute(select(Device.id, Device.current_stage)
                               .where(Device.id.in_(list(left)))).all())
    by_stage: dict = {}
    for did, stages in left.items():
        now_at = pick_stage_of(_norm_stage(cur.get(did)))
        for st in stages:
            if now_at != st:        # back on that stage before the commit: keep
                by_stage.setdefault(st, []).append(did)
    for st, ids in by_stage.items():
        for i in range(0, len(ids), 2000):
            rows = session.execute(
                select(WorkOrder).where(WorkOrder.device_id.in_(ids[i:i + 2000]), stage_clause(st),
                                        WorkOrder.status.notin_(CLOSED_WO_STATUSES))
                .order_by(WorkOrder.created_at.desc())).scalars().all()
            seen = set()
            for w in rows:
                if w.status in CLOSED_WO_STATUSES:
                    seen.add(w.device_id)
                    continue
                w.completed_at = now
                if w.device_id in seen:
                    w.status = "reassigned"     # one visit counts once
                else:
                    w.status = "completed"
                    seen.add(w.device_id)
