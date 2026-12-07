"""WorkID Status "Work Date" filter (2026-10-28): a day's work = WorkIDs
completed in the range plus WorkIDs with a PNA part marked in the range while
they were open. Open WorkIDs show the stage stored on them."""
import pathlib
import subprocess
import sys
import uuid

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.workid_helpers import rows_by_workid

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)


def _run(src):
    r = subprocess.run([sys.executable, "-c", src], capture_output=True, text=True, cwd=ROOT, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    return r.stdout.strip()


def test_work_date_completed_or_pna_marked(app_client, make_user):  # noqa: F811
    sfx = uuid.uuid4().hex[:6].upper()
    tag = f"ITWD{sfx}"
    done, pna, idle, old, late = (f"WD{c}{sfx}" for c in "ABCDE")
    _run(f"""
import asyncio, sys, uuid
from datetime import datetime
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
from models.device import Device, DeviceStage, StageMovement
from models.work_order import WorkOrder
from models.pna_part import DevicePNAPart
async def main():
    async with AsyncSessionLocal() as db:
        lot = (await db.execute(text("select id from lots limit 1"))).scalar()
        d = Device(id=uuid.uuid4(), barcode="{tag}", lot_id=lot, current_stage=DeviceStage.l1)
        db.add(d); await db.flush()
        D = lambda day, h: datetime(2026, 10, day, h, 0)
        def wo(wid, st, a, c=None, who="wd_eng"):
            db.add(WorkOrder(work_id=wid, device_id=d.id, barcode="{tag}", stage="l1", status=st,
                             created_at=a, assigned_at=a, completed_at=c,
                             assigned_username=who, assigned_name=who))
        wo("{old}", "completed", D(25, 10), D(25, 11))      # outside the day
        wo("{done}", "completed", D(27, 9), D(27, 10))      # completed on the day
        wo("{pna}", "pending", D(27, 12))                   # PNA marked on the day
        wo("{idle}", "pending", D(26, 12), who="other_eng") # open, someone else's, nothing on the day
        # PNA marked on the day, finished the day after: not on that day's view (2026-12-07)
        d2 = Device(id=uuid.uuid4(), barcode="{tag}X", lot_id=lot, current_stage=DeviceStage.qc_check)
        db.add(d2); await db.flush()
        db.add(WorkOrder(work_id="{late}", device_id=d2.id, barcode="{tag}X", stage="l1", status="completed",
                         created_at=D(27, 9), assigned_at=D(27, 9), completed_at=D(28, 10),
                         assigned_username="wd_eng", assigned_name="wd_eng"))
        db.add(DevicePNAPart(device_id=d2.id, barcode="{tag}X", part_name="RAM", source="l1",
                             marked_by="wd_eng", marked_at=D(27, 11), is_active=False))
        db.add(StageMovement(device_id=d.id, from_stage=DeviceStage.qc_check, to_stage=DeviceStage.l1,
                             moved_at=D(27, 12), moved_by="t"))
        db.add(DevicePNAPart(device_id=d.id, barcode="{tag}", part_name="Screen", source="l1",
                             marked_by="wd_eng", marked_at=D(27, 13), is_active=True))
        await db.commit()
asyncio.run(main())
""")
    try:
        u, p = make_user("admin")
        _login(app_client, u, p)
        html = app_client.get(f"/workid-status?tag={tag}&work_from=2026-10-27&work_to=2026-10-27&show_reassigned=1").text
        rows = rows_by_workid(html)
        # Finished the day after (late) is left out of the day entirely (2026-12-07)
        assert set(rows) == {done, pna}
        # Completed counts only what was completed on the day
        assert rows[done]["st"] == "completed"
        import re
        # L1/L2 card counts a tag once per day, its latest WorkID that day
        # (2026-11-21): {tag}'s done + PNA WorkIDs -> one tag, latest = pending.
        l12 = html.split('data-group="l1l2"', 1)[1].split('data-group="l3l4"', 1)[0]
        got = dict((k, int(v)) for k, v in re.findall(r'data-k="(moved|pending|started|completed)" data-server="(\d+)"', l12))
        assert got == {"pending": 1, "completed": 0}, got   # PNA WorkID; Started + Moved In removed (2026-11-27)
        assert 'name="completed_from"' not in html          # old date range hidden
        assert rows[pna]["s"] == "L1/L2 Repair"          # open: its own stage, not "Stress Test"
        allrows = rows_by_workid(app_client.get(f"/workid-status?tag={tag}&show_reassigned=1").text)
        assert {done, pna, idle, old} <= set(allrows)
    finally:
        _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        ids = "select id from devices where barcode in (:b, :bx)"
        await db.execute(text(f"delete from device_pna_parts where device_id in ({{ids}})"), {{"b": "{tag}", "bx": "{tag}X"}})
        await db.execute(text(f"delete from stage_movements where device_id in ({{ids}})"), {{"b": "{tag}", "bx": "{tag}X"}})
        await db.execute(text(f"delete from work_orders where device_id in ({{ids}})"), {{"b": "{tag}", "bx": "{tag}X"}})
        await db.execute(text("delete from devices where barcode in (:b, :bx)"), {{"b": "{tag}", "bx": "{tag}X"}})
        await db.commit()
asyncio.run(main())
""")


def test_stress_tile_pass_and_fail(app_client, make_user):  # noqa: F811
    sfx = uuid.uuid4().hex[:6].upper()
    tp, tf = f"ITSP{sfx}", f"ITSF{sfx}"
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
        a, c = datetime(2026, 10, 27, 9, 0), datetime(2026, 10, 27, 11, 0)
        for bc, frm, nxt, wid, code in (
                ("{tp}", DeviceStage.qc_check, DeviceStage.cosmetic_received, "STRS-P{sfx}", "qc"),
                ("{tf}", DeviceStage.qc_check, DeviceStage.l1, "STRS-F{sfx}", "qc"),
                ("{tp}Q", DeviceStage.final_qc, DeviceStage.final_qc_pass_hold, "FQP{sfx}", "fqc"),
                ("{tf}Q", DeviceStage.final_qc, DeviceStage.final_qc_fail_hold, "FQF{sfx}", "fqc"),
                # Cosmetic Pass = out of a Cosmetic work step (the card's rule, 2026-12-01)
                ("{tp}C", DeviceStage.cleaning, DeviceStage.final_qc, "CSP{sfx}", "clean"),
                ("{tf}C", DeviceStage.cleaning, DeviceStage.l1, "CSF{sfx}", "clean"),
                ("{tp}W", DeviceStage.water_sanding, DeviceStage.painting, "CSW{sfx}", "water")):
            d = Device(id=uuid.uuid4(), barcode=bc, lot_id=lot, current_stage=nxt)
            db.add(d); await db.flush()
            db.add(WorkOrder(work_id=wid, device_id=d.id, barcode=bc, stage=code, status="completed",
                             created_at=a, assigned_at=a, completed_at=c,
                             assigned_username="sp_eng", assigned_name="sp_eng"))
            if frm == DeviceStage.final_qc:   # same-stage "price finalized" row at the same moment
                db.add(StageMovement(device_id=d.id, from_stage=frm, to_stage=frm, moved_at=c, moved_by="t"))
            db.add(StageMovement(device_id=d.id, from_stage=frm, to_stage=nxt, moved_at=c, moved_by="t"))
        await db.commit()
asyncio.run(main())
""")
    try:
        u, p = make_user("admin")
        _login(app_client, u, p)
        html = app_client.get("/workid-status?engineer=sp_eng&work_from=2026-10-27&work_to=2026-10-27").text
        stress = html.split('data-group="stress"', 1)[1].split('data-group="cosmetic"', 1)[0]
        import re
        got = dict((k, v) for v, k in re.findall(r'data-server="(\d+)">\d+</span><span class="oxt-mlabel">(Pass|Fail)', stress))
        assert got == {"Pass": "1", "Fail": "1"}, got
        fqc = html.split('data-group="final_qc"', 1)[1].split('data-group="returned"', 1)[0]
        got = dict((k, v) for v, k in re.findall(r'data-server="(\d+)">\d+</span><span class="oxt-mlabel">(Pass|Fail)', fqc))
        assert got == {"Pass": "1", "Fail": "1"}, got
        cos = html.split('data-group="cosmetic"', 1)[1].split('data-group="final_qc"', 1)[0]
        got = dict((k, v) for v, k in re.findall(r'data-server="(\d+)">\d+</span><span class="oxt-mlabel">(Pass|Fail)', cos))
        assert got["Fail"] == "1", got          # Paint Fail (Water Sanding -> Painting) not counted
        # (Cosmetic Pass = tags at Cosmetic Completed on the date, whole factory — 2026-11-22)
        assert 'name="workid"' not in html and 'name="tag"' not in html      # search boxes hidden
        from tests.workid_helpers import export_sheet
        x = app_client.get("/workid-status/export?engineer=sp_eng&work_from=2026-10-27&work_to=2026-10-27")
        tag_rows = export_sheet(x.content, "All Tags with Repeats")
        si, fi = tag_rows[0].index("Stress Result"), tag_rows[0].index("Final QC Result")
        by_tag = {r[0]: (r[si], r[fi]) for r in tag_rows[1:]}
        assert by_tag["{tp}".format(tp=tp)] == ("Pass", None) and by_tag[tf] == ("Fail", None)
        assert by_tag[tp + "Q"] == (None, "Pass") and by_tag[tf + "Q"] == (None, "Fail")
        staff = export_sheet(x.content, "Staff Summary")
        h = staff[0]
        # per Stage and Date Completed (2026-11-27): Passed / Failed Quantity
        got = {}
        for r in staff:
            if r[0] == "sp_eng":
                b = got.setdefault(r[h.index("Stage")], [0, 0])
                b[0] += r[h.index("Passed Quantity")]
                b[1] += r[h.index("Failed Quantity")]
        assert {k: got.get(k) for k in ("Stress", "Cosmetic", "Final QC")} == \
            {"Stress": [1, 1], "Cosmetic": [1, 1], "Final QC": [1, 1]}, got
        ci = tag_rows[0].index("Cosmetic Result")
        assert {r[0]: r[ci] for r in tag_rows[1:]}[tp + "C"] == "Pass"
    finally:
        _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        ids = "select id from devices where barcode in (:a, :b, :c, :d, :e, :f, :g)"
        p = {{"a": "{tp}", "b": "{tf}", "c": "{tp}Q", "d": "{tf}Q", "e": "{tp}C", "f": "{tf}C", "g": "{tp}W"}}
        await db.execute(text(f"delete from stage_movements where device_id in ({{ids}})"), p)
        await db.execute(text(f"delete from work_orders where device_id in ({{ids}})"), p)
        await db.execute(text("delete from devices where barcode in (:a, :b, :c, :d, :e, :f, :g)"), p)
        await db.commit()
asyncio.run(main())
""")
