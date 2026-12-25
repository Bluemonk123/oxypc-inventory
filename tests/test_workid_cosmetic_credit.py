"""Cosmetic Pass credit (2026-11-03): a tag's last Cosmetic WorkID (Water
Sanding) closed the day before it moved Cosmetic Completed -> Final QC. With a
Work Date range of the move day, the Cosmetic tile counts the Pass, the Tag
Summary sheet carries it on that WorkID (added as a row, it closed before the
range) and the Staff Summary credits its engineer — not the supervisor who
moved it."""
import pathlib
import subprocess
import sys
import uuid

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)


def _run(src):
    r = subprocess.run([sys.executable, "-c", src], capture_output=True, text=True, cwd=ROOT, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    return r.stdout.strip()


def test_pass_credited_to_last_cosmetic_workid_before_range(app_client, make_user):  # noqa: F811
    sfx = uuid.uuid4().hex[:6].upper()
    tag, wid = f"CCR{sfx}", f"CCRW{sfx}"
    _run(f"""
import asyncio, sys, uuid
from datetime import datetime
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
from models.device import Device, DeviceStage, StageMovement
from models.work_order import WorkOrder
async def main():
    async with AsyncSessionLocal() as db:
        lot = (await db.execute(text("select id from lots limit 1"))).scalar()
        d = Device(id=uuid.uuid4(), barcode="{tag}", lot_id=lot, current_stage=DeviceStage.final_qc)
        db.add(d); await db.flush()
        db.add(WorkOrder(work_id="{wid}", device_id=d.id, barcode="{tag}", stage="water", status="completed",
                         created_at=datetime(2026, 10, 26, 9, 0), assigned_at=datetime(2026, 10, 26, 9, 0),
                         completed_at=datetime(2026, 10, 26, 11, 0),
                         assigned_username="ccr_eng", assigned_name="ccr_eng"))
        db.add(StageMovement(device_id=d.id, from_stage=DeviceStage.qc_check,
                             to_stage=DeviceStage.cosmetic_received, moved_at=datetime(2026, 10, 25, 10, 0), moved_by="ccr_qc"))
        db.add(StageMovement(device_id=d.id, from_stage=DeviceStage.water_sanding,
                             to_stage=DeviceStage.cosmetic_completed, moved_at=datetime(2026, 10, 26, 11, 0), moved_by="ccr_eng"))
        db.add(StageMovement(device_id=d.id, from_stage=DeviceStage.cosmetic_completed,
                             to_stage=DeviceStage.final_qc, moved_at=datetime(2026, 10, 27, 15, 0), moved_by="ccr_sup"))
        await db.commit()
asyncio.run(main())
""")
    try:
        u, p = make_user("admin")
        _login(app_client, u, p)
        import re
        html = app_client.get(f"/workid-status?tag={tag}&work_from=2026-10-27&work_to=2026-10-27").text
        def lines(day):
            h = app_client.get(f"/workid-status?tag={tag}&work_from={day}&work_to={day}").text
            c = h.split('data-group="cosmetic"', 1)[1].split('data-group="final_qc"', 1)[0]
            return dict((k, int(v)) for v, k in re.findall(r'data-server="(\d+)">\d+</span><span class="oxt-mlabel">([^<]+)', c))
        # 2026-11-22: tags sitting in Cosmetic on the date — Pending = any
        # Cosmetic stage, Started = Cleaning..Water Sanding; Pass = moved to Final QC in the range.
        # Started line hidden on the cards (2026-11-27, Pankaj).
        assert lines("2026-10-25") == {"Pending": 1, "Pass": 0, "Fail": 0}
        assert lines("2026-10-26") == {"Pending": 1, "Pass": 0, "Fail": 0}     # waits in Cosmetic Completed
        assert lines("2026-10-27") == {"Pending": 0, "Pass": 1, "Fail": 0}     # moved on to Final QC (2026-12-25)
        from tests.workid_helpers import export_sheet
        # The export follows the card: nothing on 26-10 (Water Sanding ->
        # Cosmetic Completed), Pass on 27-10 (-> Final QC).
        x26 = app_client.get("/workid-status/export?engineer=ccr_eng&work_from=2026-10-26&work_to=2026-10-26")
        r26 = export_sheet(x26.content, "All Tags")
        assert not [r for r in r26[1:] if r[0] == tag and r[r26[0].index("Status")] == "Pass"]
        x = app_client.get("/workid-status/export?engineer=ccr_eng&work_from=2026-10-27&work_to=2026-10-27")
        rows = export_sheet(x.content)
        h = rows[0]
        mine = [r for r in rows[1:] if r[0] == tag]
        # One column per card holding Pass / Fail (2026-12-04; was Cosmetic Pass / Cosmetic Fail)
        assert len(mine) == 1 and mine[0][h.index("Cosmetic")] == "Pass", mine
        staff = export_sheet(x.content, "Staff Summary")
        sh = staff[0]
        eng = [r for r in staff if r[0] == "ccr_eng" and r[sh.index("Stage")] == "Cosmetic"]
        assert eng and sum(r[sh.index("Passed Quantity")] for r in eng) == 1, staff   # per Date Completed (2026-11-27)
    finally:
        _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        ids = "select id from devices where barcode = :t"
        await db.execute(text(f"delete from stage_movements where device_id in ({{ids}})"), {{"t": "{tag}"}})
        await db.execute(text(f"delete from work_orders where device_id in ({{ids}})"), {{"t": "{tag}"}})
        await db.execute(text("delete from devices where barcode = :t"), {{"t": "{tag}"}})
        await db.commit()
asyncio.run(main())
""")


def test_pass_is_the_move_to_final_qc_only(app_client, make_user):  # noqa: F811
    """2026-12-25 (Pankaj): Cleaning -> Final QC is a Pass; Cleaning ->
    Cosmetic Completed isn't one yet; Cosmetic Received -> Final QC (cosmetic
    skipped) never is."""
    sfx = uuid.uuid4().hex[:6].upper()
    tags = [f"CCL{sfx}A", f"CCL{sfx}B", f"CCL{sfx}C"]
    _run(f"""
import asyncio, sys, uuid
from datetime import datetime
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
from models.device import Device, DeviceStage, StageMovement
async def main():
    async with AsyncSessionLocal() as db:
        lot = (await db.execute(text("select id from lots limit 1"))).scalar()
        for tag, to in (("{tags[0]}", DeviceStage.cosmetic_completed), ("{tags[1]}", DeviceStage.final_qc)):
            d = Device(id=uuid.uuid4(), barcode=tag, lot_id=lot, current_stage=to)
            db.add(d); await db.flush()
            db.add(StageMovement(device_id=d.id, from_stage=DeviceStage.cosmetic_received,
                                 to_stage=DeviceStage.cleaning, moved_at=datetime(2026, 10, 25, 10, 0), moved_by="ccl"))
            db.add(StageMovement(device_id=d.id, from_stage=DeviceStage.cleaning,
                                 to_stage=to, moved_at=datetime(2026, 10, 26, 11, 0), moved_by="ccl"))
        d = Device(id=uuid.uuid4(), barcode="{tags[2]}", lot_id=lot, current_stage=DeviceStage.final_qc)
        db.add(d); await db.flush()
        db.add(StageMovement(device_id=d.id, from_stage=DeviceStage.cosmetic_received,
                             to_stage=DeviceStage.final_qc, moved_at=datetime(2026, 10, 26, 12, 0), moved_by="ccl"))
        await db.commit()
asyncio.run(main())
""")
    try:
        u, p = make_user("admin")
        _login(app_client, u, p)
        import re
        h = app_client.get(f"/workid-status?tag=CCL{sfx}&work_from=2026-10-26&work_to=2026-10-26").text
        c = h.split('data-group="cosmetic"', 1)[1].split('data-group="final_qc"', 1)[0]
        got = dict((k, int(v)) for v, k in re.findall(r'data-server="(\d+)">\d+</span><span class="oxt-mlabel">([^<]+)', c))
        assert got.get("Pass") == 1, got
    finally:
        _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        ids = "select id from devices where barcode like :t"
        await db.execute(text(f"delete from stage_movements where device_id in ({{ids}})"), {{"t": "CCL{sfx}%"}})
        await db.execute(text("delete from devices where barcode like :t"), {{"t": "CCL{sfx}%"}})
        await db.commit()
asyncio.run(main())
""")
