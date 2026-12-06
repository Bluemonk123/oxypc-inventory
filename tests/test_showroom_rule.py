"""Moving a tag to the Showroom sets its stage (2026-12-06, Pankaj).

* L1 (any stage outside the list below) -> Ready to Sale, grade kept,
  Stage History + audit row written.
* Scrap for Sale -> stage kept, grade Scrap.
* Sold -> nothing changes.
* A stage picked in the same save is left alone.
* A move to a non-Showroom location changes nothing."""
import pathlib
import subprocess
import sys
import uuid

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)


def test_move_to_showroom_sets_stage_and_grade():
    tag = "ZZSHR" + uuid.uuid4().hex[:6].upper()
    r = subprocess.run([sys.executable, "-c", f"""
import asyncio, sys, uuid
sys.path.insert(0, r"{ROOT}")
import services.repair_location, services.showroom_rule, services.stage_wo_autoclose  # noqa  (loaded by main.py)
from sqlalchemy import text, select
from database import AsyncSessionLocal
from models.device import Device, DeviceStage, DeviceGrade
from models.location import DeviceLocationLog, LocationAction, StorageLocation, ZoneType
async def main():
    async with AsyncSessionLocal() as db:
        show = (await db.execute(select(StorageLocation.id).where(StorageLocation.zone == ZoneType.showroom))).scalars().first()
        trc = (await db.execute(select(StorageLocation.id).where(StorageLocation.unit_id == 'TRC-FLOOR'))).scalar()
        uid = (await db.execute(text("select id from users limit 1"))).scalar()
        lot = (await db.execute(text("select id from lots limit 1"))).scalar()
        if not (show and trc and uid and lot):
            print("SKIP"); return
        mk = lambda sfx, st, gr: Device(id=uuid.uuid4(), barcode="{tag}" + sfx, lot_id=lot, current_stage=st,
                                        grade=gr, device_type="Laptop", is_active=True, is_trashed=False)
        rep, scr, sold, pick, other = (mk("A", DeviceStage.l1, DeviceGrade.B), mk("B", DeviceStage.scrap_for_sale, DeviceGrade.C),
                                       mk("C", DeviceStage.sold, DeviceGrade.A), mk("D", DeviceStage.stock_in, DeviceGrade.B),
                                       mk("E", DeviceStage.stock_in, DeviceGrade.B))
        devs = [rep, scr, sold, pick, other]
        db.add_all(devs); await db.commit()
        log = lambda d, loc: DeviceLocationLog(device_id=d.id, location_id=loc, action=LocationAction.moved, actor_id=uid)
        db.add_all([log(rep, show), log(scr, show), log(sold, show), log(other, trc)])
        pick.current_stage = DeviceStage.l3                  # stage chosen in the same save
        db.add(log(pick, show))
        await db.commit()
        for d in devs: await db.refresh(d)
        hist = (await db.execute(text("select count(*) from stage_movements where device_id = :d and to_stage = 'ready_to_sale' and notes like 'Auto: moved to Showroom%'"), {{"d": rep.id}})).scalar()
        aud = (await db.execute(text("select count(*) from audit_logs where record_id in (:a, :b) and action like 'SHOWROOM_AUTO_%'"), {{"a": str(rep.id), "b": str(scr.id)}})).scalar()
        print(rep.current_stage.value, rep.grade.value, scr.current_stage.value, scr.grade.value,
              sold.current_stage.value, sold.grade.value, pick.current_stage.value, other.current_stage.value, hist, aud)
        ids = [str(d.id) for d in devs]
        for t in ("audit_logs", ):
            await db.execute(text("delete from audit_logs where record_id = any(:i)"), {{"i": ids}})
        for t in ("stage_movements", "device_location_logs", "work_orders"):
            await db.execute(text(f"delete from {{t}} where device_id = any(cast(:i as uuid[]))"), {{"i": ids}})
        await db.execute(text("delete from devices where id = any(cast(:i as uuid[]))"), {{"i": ids}})
        await db.commit()
asyncio.run(main())
"""], capture_output=True, text=True, cwd=ROOT, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    out = r.stdout.strip().splitlines()[-1]
    if out == "SKIP":
        return
    assert out == "ready_to_sale B scrap_for_sale scrap sold A l3 stock_in 1 2", out


def test_rule_is_loaded_at_startup():
    src = (pathlib.Path(ROOT) / "main.py").read_text(encoding="utf-8")
    assert src.index("import services.showroom_rule") < src.index("import services.stage_wo_autoclose")
