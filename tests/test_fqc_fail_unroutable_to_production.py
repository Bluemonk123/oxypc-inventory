"""Final QC Fail (2026-12-03, Pankaj): a failed tag that can't be routed by its
Failure Reason goes to TRC Production for Production Manager to move, instead
of staying in Final QC Fail Hold."""
from tests.test_customise_grn import _q
from tests.test_form_field_maxlength import _run, ROOT

BC = "ZZFQC-UNROUTE-1"


def _cleanup():
    _q(f"delete from stage_movements where device_id in (select id from devices where barcode = '{BC}')")
    _q(f"delete from devices where barcode = '{BC}'")


def test_unroutable_fail_lands_in_trc_production():
    _cleanup()
    try:
        out = _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import select
from database import AsyncSessionLocal
from models.lot import Lot
from models.device import Device, DeviceStage
from routers.cosmetic import _route_failed_device

class U:
    username = "zz_fqc_test"

async def main():
    async with AsyncSessionLocal() as db:
        lot = (await db.execute(select(Lot).limit(1))).scalars().first()
        d = Device(barcode="{BC}", lot_id=lot.id, brand="X", model="Y",
                   current_stage=DeviceStage.final_qc_fail_hold, fqc_failure_reason="ZZ Not A Reason")
        db.add(d)
        await db.flush()
        why = await _route_failed_device(db, d, U(), " (auto on Fail)")
        await db.commit()
        print(repr(why), d.current_stage.value)
asyncio.run(main())
""")
        assert out.splitlines()[-1] == "None trc_production", out
        note = _q(f"select notes from stage_movements where device_id = (select id from devices where barcode = '{BC}') "
                  "and to_stage = 'trc_production'")
        assert "sent to TRC Production" in note and "no recognised Failure Reason" in note
    finally:
        _cleanup()
