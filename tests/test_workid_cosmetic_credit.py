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


def test_one_completed_date_single_day_and_range(app_client, make_user):  # noqa: F811
    """2026-12-26 (Pankaj): a Cosmetic Pass row has one Completed Date, the day it
    moved to Final QC. Every Completed Date is inside the dates picked, and the
    sheet's Pass rows are the card's number — for one day and for a range.
      A: work done 21, Cosmetic Completed -> Final QC 25
      B: work done 21, Water Sanding -> Final QC 25 (bypass)
      C: Cosmetic Received -> Final QC 25 (no work done: never a Pass)
      D: passed 21, back to L1/L2 23, passed again 25
      E: moved to Final QC 25, its WorkID closed only on 26"""
    import re
    from datetime import date, datetime
    from tests.workid_helpers import export_sheet
    sfx = uuid.uuid4().hex[:6].upper()
    T = f"COD{sfx}"
    _run(f"""
import asyncio, sys, uuid
from datetime import datetime
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
from models.device import Device, DeviceStage as S, StageMovement
from models.work_order import WorkOrder
at = lambda d, h: datetime(2026, 10, d, h, 0)
async def main():
    async with AsyncSessionLocal() as db:
        lot = (await db.execute(text("select id from lots limit 1"))).scalar()
        async def tag(x, moves, work):
            d = Device(id=uuid.uuid4(), barcode="{T}" + x, lot_id=lot, current_stage=S.final_qc)
            db.add(d); await db.flush()
            for f, t, w in moves:
                db.add(StageMovement(device_id=d.id, from_stage=f, to_stage=t, moved_at=w, moved_by="cod_sup"))
            for n, (a, b) in enumerate(work):
                db.add(WorkOrder(work_id=f"W{T}{{x}}{{n}}", device_id=d.id, barcode="{T}" + x, stage="water", status="completed",
                                 created_at=a, assigned_at=a, completed_at=b, assigned_username="cod_eng", assigned_name="cod_eng"))
        R, W, C, F = S.cosmetic_received, S.water_sanding, S.cosmetic_completed, S.final_qc
        await tag("A", [(R, W, at(21, 9)), (W, C, at(21, 11)), (C, F, at(25, 15))], [(at(21, 9), at(21, 11))])
        await tag("B", [(R, W, at(21, 9)), (W, F, at(25, 15))], [(at(21, 9), at(21, 11))])
        await tag("C", [(R, F, at(25, 12))], [])
        await tag("D", [(R, W, at(21, 9)), (W, F, at(21, 11)), (F, S.l1, at(23, 10)), (S.l1, R, at(24, 10)), (R, W, at(25, 9)), (W, F, at(25, 11))],
                  [(at(21, 9), at(21, 11)), (at(25, 9), at(25, 11))])
        await tag("E", [(R, W, at(25, 9)), (W, F, at(25, 11))], [(at(25, 9), at(26, 10))])
        await db.commit()
asyncio.run(main())
""")
    try:
        u, p = make_user("admin")
        _login(app_client, u, p)
        def look(lo, hi):
            q = f"tag={T}&work_from=2026-10-{lo}&work_to=2026-10-{hi}"
            c = app_client.get(f"/workid-status?{q}").text.split('data-group="cosmetic"', 1)[1].split('data-group="final_qc"', 1)[0]
            card = dict((k, int(v)) for v, k in re.findall(r'data-server="(\d+)">\d+</span><span class="oxt-mlabel">([^<]+)', c))["Pass"]
            x = app_client.get(f"/workid-status/export?{q}").content
            rows = export_sheet(x, "All Tags")
            h = rows[0]
            iS, iC, iT = h.index("Status"), h.index("Completed Date"), h.index("Tag Number")
            for sheet in ("All Tags", "Tags of Stages"):
                rs = export_sheet(x, sheet)
                for r in rs[1:]:
                    v = r[rs[0].index("Completed Date")]
                    if isinstance(v, (date, datetime)):
                        assert lo <= v.day <= hi, (sheet, lo, hi, r)
            passed = sorted((r[iT][-1], r[iC].day) for r in rows[1:] if r[iS] == "Pass")
            stage = sum(r[3] for r in export_sheet(x, "Stage Summary") if r[0] == "Cosmetic")
            staff = sum(r[3] for r in export_sheet(x, "Staff Summary") if r[1] == "Cosmetic")
            assert card == len(passed) == stage == staff, (lo, hi, card, passed, stage, staff)
            return passed
        assert look(21, 21) == [("D", 21)]
        assert look(25, 25) == [("A", 25), ("B", 25), ("D", 25), ("E", 25)]
        assert look(21, 25) == [("A", 25), ("B", 25), ("D", 25), ("E", 25)]
        assert look(22, 24) == []
    finally:
        _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        ids = "select id from devices where barcode like :t"
        for t in ("stage_movements", "work_orders"):
            await db.execute(text(f"delete from {{t}} where device_id in ({{ids}})"), {{"t": "{T}%"}})
        await db.execute(text("delete from devices where barcode like :t"), {{"t": "{T}%"}})
        await db.commit()
asyncio.run(main())
""")


def test_fail_credits_this_visit_only(app_client, make_user):  # noqa: F811
    """2026-12-26 (Pankaj): a Fail is named after this visit's work, never an
    earlier visit's.  A: failed at Cosmetic Received, nobody assigned.
    B: failed from Cosmetic Received, picked by cof_recv.  C: failed from Cleaning."""
    from tests.workid_helpers import export_sheet
    sfx = uuid.uuid4().hex[:6].upper()
    T = f"COF{sfx}"
    _run(f"""
import asyncio, sys, uuid
from datetime import datetime
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
from models.device import Device, DeviceStage as S, StageMovement
from models.work_order import WorkOrder
from routers.workid_status import _build_code_stage
code = {{getattr(v, "value", v): k for k, v in _build_code_stage().items()}}
at = lambda d, h: datetime(2026, 10, d, h, 0)
async def main():
    async with AsyncSessionLocal() as db:
        lot = (await db.execute(text("select id from lots limit 1"))).scalar()
        R, K, W, F = S.cosmetic_received, S.cleaning, S.water_sanding, S.final_qc
        for x, now in (("A", None), ("B", ("cosmetic_received", "cof_recv")), ("C", ("cleaning", "cof_clean"))):
            d = Device(id=uuid.uuid4(), barcode="{T}" + x, lot_id=lot, current_stage=S.l1)
            db.add(d); await db.flush()
            mv = [(S.qc_check, R, at(20, 9)), (R, W, at(20, 10)), (W, F, at(20, 12)), (F, S.l1, at(21, 9)), (S.qc_check, R, at(24, 9))]
            mv += [(R, K, at(25, 10)), (K, S.l1, at(25, 12))] if x == "C" else [(R, S.l1, at(25, 12))]
            for f, t, w in mv:
                db.add(StageMovement(device_id=d.id, from_stage=f, to_stage=t, moved_at=w, moved_by="cof_sup"))
            work = [("water_sanding", "cof_old", at(20, 10), at(20, 12))] + ([(now[0], now[1], at(25, 10), at(25, 12))] if now else [])
            for n, (st, who, a, b) in enumerate(work):
                db.add(WorkOrder(work_id=f"W{T}{{x}}{{n}}", device_id=d.id, barcode="{T}" + x, stage=code[st], status="completed",
                                 created_at=a, assigned_at=a, completed_at=b, assigned_username=who, assigned_name=who))
        await db.commit()
asyncio.run(main())
""")
    try:
        u, p = make_user("admin")
        _login(app_client, u, p)
        def rows(lo, hi, status):
            rs = export_sheet(app_client.get(f"/workid-status/export?tag={T}&work_from=2026-10-{lo}&work_to=2026-10-{hi}").content, "All Tags")
            g = [rs[0].index(c) for c in ("Tag Number", "Engineer Name", "Stage", "Completed Date", "Cosmetic Result")]
            return sorted((r[g[0]][-1], r[g[1]], r[g[2]], r[g[3]].day) for r in rs[1:] if r[g[4]] == status)
        want = [("A", "cof_sup", "Cosmetic (no WorkID)", 25), ("B", "cof_recv", "Cosmetic Received", 25), ("C", "cof_clean", "Cleaning", 25)]
        assert rows(25, 25, "Fail") == want
        assert rows(20, 25, "Fail") == want
        passed = [(x, "cof_old", "Water Sanding", 20) for x in "ABC"]     # the earlier visit keeps its own Pass
        assert rows(20, 20, "Pass") == passed and rows(20, 25, "Pass") == passed
        # card = All Tags = Stage Summary = Staff Summary, Pass and Fail, every day and range
        import re
        from datetime import date, datetime
        for lo in range(19, 27):
            for hi in range(lo, 27):
                q = f"tag={T}&work_from=2026-10-{lo}&work_to=2026-10-{hi}"
                c = app_client.get(f"/workid-status?{q}").text.split('data-group="cosmetic"', 1)[1].split('data-group="final_qc"', 1)[0]
                card = dict((k, int(v)) for v, k in re.findall(r'data-server="(\d+)">\d+</span><span class="oxt-mlabel">([^<]+)', c))
                x = app_client.get(f"/workid-status/export?{q}").content
                al, st, sf = (export_sheet(x, n) for n in ("All Tags", "Stage Summary", "Staff Summary"))
                iR, iC = al[0].index("Cosmetic Result"), al[0].index("Completed Date")
                n = [sum(r[iR] == v for r in al[1:]) for v in ("Pass", "Fail")]
                assert n == [card["Pass"], card["Fail"]] == [3 if lo <= 20 <= hi else 0, 3 if lo <= 25 <= hi else 0], (lo, hi, n, card)
                assert n == [sum(r[i] for r in st if r[0] == "Cosmetic") for i in (3, 4)], (lo, hi, st)
                assert n == [sum(r[i] for r in sf if r[1] == "Cosmetic") for i in (3, 4)], (lo, hi, sf)
                assert all(lo <= r[iC].day <= hi for r in al[1:] if isinstance(r[iC], (date, datetime))), (lo, hi)
    finally:
        _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        ids = "select id from devices where barcode like :t"
        for t in ("stage_movements", "work_orders"):
            await db.execute(text(f"delete from {{t}} where device_id in ({{ids}})"), {{"t": "{T}%"}})
        await db.execute(text("delete from devices where barcode like :t"), {{"t": "{T}%"}})
        await db.commit()
asyncio.run(main())
""")
