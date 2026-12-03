"""No Final QC Pass Hold / Fail Hold (2026-12-03, Pankaj): a Final QC Pass is
one move Final QC -> Ready for Sale noted "Final QC Passed — ...", a Fail one
move Final QC -> its routed stage noted "Final QC Failed — ...". Reports must
count old (hold) and new passes / fails exactly once each."""
from tests.test_customise_grn import _q
from tests.test_form_field_maxlength import _run, ROOT

BC = "ZZFQC-NOHOLD-"


def _cleanup():
    _q(f"delete from stage_movements where device_id in (select id from devices where barcode like '{BC}%')")
    _q(f"delete from device_location_logs where device_id in (select id from devices where barcode like '{BC}%')")
    _q(f"delete from stock_transfers where barcode like '{BC}%'")
    _q(f"delete from work_orders where barcode like '{BC}%'")
    _q(f"delete from devices where barcode like '{BC}%'")


def test_pass_and_fail_move_straight_on_and_are_counted_once():
    _cleanup()
    try:
        out = _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import select, func
from database import AsyncSessionLocal
from models.lot import Lot
from models.device import Device, DeviceStage, StageMovement
from routers.cosmetic import _release_passed_device, _route_failed_device
from services.fqc_events import fqc_pass_movement, is_fqc_pass
from routers.workid_status import _qc_verdict

from models.user import User

async def main():
    async with AsyncSessionLocal() as db:
        U = lambda: u_row
        u_row = (await db.execute(select(User).limit(1))).scalars().first()
        lot = (await db.execute(select(Lot).limit(1))).scalars().first()
        new_p = Device(barcode="{BC}P", lot_id=lot.id, brand="X", model="Y", current_stage=DeviceStage.final_qc)
        new_f = Device(barcode="{BC}F", lot_id=lot.id, brand="X", model="Y", current_stage=DeviceStage.final_qc,
                       fqc_failure_reason="ZZ Not A Reason")
        old_p = Device(barcode="{BC}O", lot_id=lot.id, brand="X", model="Y", current_stage=DeviceStage.ready_to_sale)
        bulk = Device(barcode="{BC}B", lot_id=lot.id, brand="X", model="Y", current_stage=DeviceStage.ready_to_sale)
        db.add_all([new_p, new_f, old_p, bulk])
        await db.flush()
        # old-style pass: Final QC -> Pass Hold -> Ready; a bulk Customise move Final QC -> Ready (never a pass)
        db.add_all([
            StageMovement(device_id=old_p.id, from_stage=DeviceStage.final_qc, to_stage=DeviceStage.final_qc_pass_hold,
                          moved_by="t", notes="Final QC Passed — ok"),
            StageMovement(device_id=old_p.id, from_stage=DeviceStage.final_qc_pass_hold, to_stage=DeviceStage.ready_to_sale,
                          moved_by="t", notes="Moved to Inventory on Final QC Pass (auto)"),
            StageMovement(device_id=bulk.id, from_stage=DeviceStage.final_qc, to_stage=DeviceStage.ready_to_sale,
                          moved_by="t", notes="Bulk Customise modal — bulk Move to Stage"),
        ])
        await _release_passed_device(db, new_p, U(), "Final QC Passed — looks good")
        why = await _route_failed_device(db, new_f, U(), " (auto on Fail)", fail_note="Final QC Failed — Hardware. no display")
        await db.commit()
        ids = [new_p.id, new_f.id, old_p.id, bulk.id]
        mv = (await db.execute(select(StageMovement).where(StageMovement.device_id.in_(ids)))).scalars().all()
        holds = [m for m in mv if m.to_stage in (DeviceStage.final_qc_pass_hold, DeviceStage.final_qc_fail_hold)
                 and m.device_id in (new_p.id, new_f.id)]
        passes = (await db.execute(select(StageMovement.device_id).where(StageMovement.device_id.in_(ids),
                                                                          fqc_pass_movement()))).scalars().all()
        py_passes = [m.device_id for m in mv if is_fqc_pass(m.from_stage, m.to_stage, m.notes)]
        f_mv = [m for m in mv if m.device_id == new_f.id]
        verdicts = sorted(_qc_verdict("final_qc", m.to_stage) for m in mv
                          if m.from_stage == DeviceStage.final_qc and m.device_id in (new_p.id, new_f.id))
        name = {{new_p.id: "P", new_f.id: "F", old_p.id: "O", bulk.id: "B"}}
        print("why", repr(why))
        print("stages", new_p.current_stage.value, new_f.current_stage.value)
        print("holds", len(holds))
        print("passes", "".join(sorted(name[i] for i in passes)), "".join(sorted(name[i] for i in py_passes)))
        print("fail", len(f_mv), f_mv[0].from_stage.value, f_mv[0].notes.startswith("Final QC Failed — Hardware"))
        print("verdicts", ",".join(verdicts))
asyncio.run(main())
""")
        lines = dict(l.split(" ", 1) for l in out.splitlines() if " " in l)
        assert lines["why"] == "None"
        assert lines["stages"] == "ready_to_sale trc_production"
        assert lines["holds"] == "0"                                  # no hold stage written any more
        assert lines["passes"] == "OP OP"                              # old + new pass once each; bulk move not a pass
        assert lines["fail"] == "1 final_qc True"                      # one direct move, Fail note kept
        assert lines["verdicts"] == "fail,pass"                        # WorkID Status / Repair Summary verdicts
    finally:
        _cleanup()


def test_hold_stages_not_offered_in_dropdowns():
    from models.device import DROPDOWN_STAGES, DeviceStage
    assert DeviceStage.final_qc_pass_hold not in DROPDOWN_STAGES
    assert DeviceStage.final_qc_fail_hold not in DROPDOWN_STAGES
    assert DeviceStage.final_qc in DROPDOWN_STAGES
