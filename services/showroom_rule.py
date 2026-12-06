"""Moving a tag to the Showroom sets its stage (2026-12-06, Pankaj).

Whenever a tag is moved to a location in the Showroom zone (any path that
writes a DeviceLocationLog: Transfers / floor movement, Location assign,
pick-up / place-back, Bulk Customise, ReGRN...), its stage follows:

* Scrap for Sale            -> stage stays, grade becomes Scrap
* Sold, Returned, RMA,
  Scrapped, On Rent         -> nothing changes
* Ready to Sale             -> nothing changes
* any other stage (Stock In, IQC, TRC Production, L1/L2, L3/L4, Stress,
  Cosmetic, Final QC incl. Pass / Fail Hold...) -> Ready to Sale, grade kept

So a tag can't sit in the Showroom while its stage says it is in repair
(54 L1 tags did after a ReGRN on 2 Dec). A tag whose stage was changed in the
same save is left alone — that stage was chosen on purpose.

Each change writes a Stage History row (stage) and an audit row (stage or
grade); a tag leaving repair has its open WorkIDs closed by
services/stage_wo_autoclose, as for any other stage move. Done at flush, like the TRC Floor rule
(services/repair_location.py), so every code path is covered.
"""
import json

from sqlalchemy import event, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import get_history

from models.device import Device, DeviceStage, DeviceGrade, StageMovement

UNCHANGED_STAGES = frozenset([
    DeviceStage.ready_to_sale, DeviceStage.sold, DeviceStage.returned, DeviceStage.rma,
    DeviceStage.scrapped, DeviceStage.on_rent,
])


def _stage(v):
    if v is None:
        return None
    try:
        return DeviceStage(v.value if hasattr(v, "value") else v)
    except ValueError:
        return None


@event.listens_for(Session, "before_flush")
def _showroom_sets_stage(session, flush_context, instances):
    from models.location import DeviceLocationLog, StorageLocation, ZoneType
    logs = [o for o in session.new if isinstance(o, DeviceLocationLog) and o.location_id is not None]
    if not logs:
        return
    with session.no_autoflush:
        loc_ids = {l.location_id for l in logs}
        showroom = set(session.execute(select(StorageLocation.id).where(
            StorageLocation.id.in_(loc_ids), StorageLocation.zone == ZoneType.showroom)).scalars().all())
        if not showroom:
            return
        from models.engines import AuditLog
        from services.repair_location import current_user_id, current_user_name
        from utils.timezone import app_now
        now = app_now()
        who = current_user_name.get() or "System"
        seen = set()
        for log in logs:
            if log.location_id not in showroom or log.device_id in seen:
                continue
            seen.add(log.device_id)
            d = session.get(Device, log.device_id)
            if d is None or d.is_trashed:
                continue
            if get_history(d, "current_stage").has_changes():
                continue                               # stage picked in this same save
            st = _stage(d.current_stage)
            if st is None or st in UNCHANGED_STAGES:
                continue
            if st == DeviceStage.scrap_for_sale:
                if d.grade != DeviceGrade.scrap:
                    old_grade = d.grade.value if d.grade else None
                    d.grade = DeviceGrade.scrap
                    d.updated_at = now
                    session.add(AuditLog(
                        user_id=current_user_id.get(), username=who, action="SHOWROOM_AUTO_GRADE",
                        table_name="devices", record_id=str(d.id), timestamp=now,
                        old_value=json.dumps({"barcode": d.barcode, "grade": old_grade}),
                        new_value=json.dumps({"barcode": d.barcode, "grade": "scrap"}),
                        notes="Auto: Scrap for Sale tag moved to Showroom — grade set to Scrap"))
                continue
            # Everything else -> Ready to Sale (grade unchanged).
            open_mv = session.execute(select(StageMovement).where(
                StageMovement.device_id == d.id, StageMovement.to_stage == st,
                StageMovement.exited_at.is_(None)).order_by(StageMovement.moved_at.desc())).scalars().first()
            if open_mv is not None:
                open_mv.exited_at = now
            d.current_stage = DeviceStage.ready_to_sale
            d.updated_at = now
            session.add(StageMovement(
                device_id=d.id, from_stage=st, to_stage=DeviceStage.ready_to_sale, moved_by=who[:50],
                moved_at=now, notes="Auto: moved to Showroom — stage set to Ready to Sale"))
            session.add(AuditLog(
                user_id=current_user_id.get(), username=who, action="SHOWROOM_AUTO_READY_TO_SALE",
                table_name="devices", record_id=str(d.id), timestamp=now,
                old_value=json.dumps({"barcode": d.barcode, "stage": st.value}),
                new_value=json.dumps({"barcode": d.barcode, "stage": "ready_to_sale"}),
                notes="Auto: moved to Showroom — stage set to Ready to Sale"))
            # Its open WorkIDs close via services/stage_wo_autoclose (loaded after
            # this module, so its flush hook sees this stage change).
