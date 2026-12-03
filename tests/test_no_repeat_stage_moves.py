"""Repeat / stale submits (2026-12-02, Pankaj) — causes of Data Fixes cards
coming back after they were fixed:
  * L1/L2 Mark Complete sent twice added a second "moved to Stress Test" and a
    second pending STRS- WorkID;
  * a Stress result (Complete / Fail) from a stale panel moved a tag that had
    already left Stress Test, leaving its L1/L2 WorkID open;
  * a tag whose first IQC record was created outside IQC got no NEW copy."""
import uuid

from tests.test_l1l2_complete_customer_return import _run, ROOT
from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)


def _seed(bc, stage):
    return _run(f"""
import asyncio, sys, uuid
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import select
from database import AsyncSessionLocal
from models.lot import Lot
from models.device import Device, DeviceStage
async def main():
    async with AsyncSessionLocal() as db:
        lot = (await db.execute(select(Lot).limit(1))).scalars().first()
        d = Device(id=uuid.uuid4(), barcode="{bc}", lot_id=lot.id, brand="HP", model="840 G6",
                   current_stage=DeviceStage.{stage}, l1l2_status="Repair Started")
        db.add(d); await db.commit(); print(d.id)
asyncio.run(main())
""")


def _q(sql):
    return _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        r = await db.execute(text(\"\"\"{sql}\"\"\")); await db.commit()
        try: print(r.scalar())
        except Exception: pass
asyncio.run(main())
""")


def _drop(bc):
    ids = f"(select id from devices where barcode = '{bc}')"
    for t in ("work_orders where barcode = '%s'" % bc, f"stage_movements where device_id in {ids}",
              f"iqc_snapshots where device_id in {ids}", f"iqc_inspections where device_id in {ids}",
              f"stress_test_results where device_id in {ids}"):
        try:
            _q(f"delete from {t}")
        except AssertionError:
            pass
    _q(f"delete from devices where barcode = '{bc}'")


def test_mark_complete_twice_makes_one_stress_workid(app_client, make_user):  # noqa: F811
    bc = "ITRPT" + uuid.uuid4().hex[:6].upper()
    did = _seed(bc, "l1")
    try:
        u, pw = make_user("admin")
        _login(app_client, u, pw)
        csrf = app_client.cookies.get("csrf_token") or "dummy"
        for n in range(3):
            r = app_client.post("/repair/l1l2-complete-to-stress", data={"csrf_token": csrf, "device_id": did},
                                headers={"X-CSRF-Token": csrf}, follow_redirects=False)
            assert r.status_code == 302
            assert ("error" in r.headers["location"]) == (n > 0), r.headers["location"]
        assert _q(f"select count(*) from work_orders where barcode = '{bc}' and work_id like 'STRS-%'") == "1"
        assert _q(f"select count(*) from stage_movements m join devices d on d.id = m.device_id "
                  f"where d.barcode = '{bc}' and m.to_stage = 'qc_check'") == "1"
    finally:
        _drop(bc)


def test_stress_result_refused_once_tag_left_stress(app_client, make_user):  # noqa: F811
    bc = "ITRPS" + uuid.uuid4().hex[:6].upper()
    _seed(bc, "l1")
    try:
        u, pw = make_user("admin")
        _login(app_client, u, pw)
        csrf = app_client.cookies.get("csrf_token") or "dummy"
        r = app_client.post(f"/stress/{bc}/complete-to-paint", data={"csrf_token": csrf},
                            headers={"X-CSRF-Token": csrf})
        assert r.status_code == 409 and "no longer at Stress Test" in r.text
        r = app_client.post(f"/stress/{bc}/fail", data={"csrf_token": csrf, "engineer_user_id": str(uuid.uuid4())},
                            headers={"X-CSRF-Token": csrf})
        assert r.status_code == 409
        assert _q(f"select current_stage from devices where barcode = '{bc}'") == "l1"
    finally:
        _drop(bc)


def test_first_iqc_record_outside_intake_gets_new_copy():
    bc = "ITRPI" + uuid.uuid4().hex[:6].upper()
    did = _seed(bc, "stock_in")
    try:
        _run(f"""
import asyncio, sys, uuid
sys.path.insert(0, r"{ROOT}")
from database import AsyncSessionLocal
import models  # noqa
import services.iqc_snapshot  # noqa: F401  (the NEW-copy hook, loaded by main.py in the app)
from models.iqc_inspection import IQCInspection
async def main():
    async with AsyncSessionLocal() as db:
        db.add(IQCInspection(device_id=uuid.UUID("{did}")))
        await db.commit()
asyncio.run(main())
""")
        assert _q(f"select count(*) from iqc_snapshots where device_id = '{did}' and kind = 'NEW'") == "1"
    finally:
        _drop(bc)
