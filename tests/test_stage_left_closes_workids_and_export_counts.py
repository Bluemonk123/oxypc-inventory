"""2026-12-04 (Pankaj): Data Fixes kept finding WorkIDs left open, and the
Team Productivity export didn't add up to the WorkID Status cards.

* A tag that leaves L1/L2, L3/L4, Stress, Final QC or RMA closes that
  stage's WorkIDs still open at commit (newest completed, older reassigned);
  Request L3/L4 keeps the L1/L2 WorkID open.
* PNA clears when a tag leaves repair to Scrap for Sale (and the other
  past-repair stages).
* The export's Stage Summary counts only the WorkIDs a card counted — a tag
  once per day per card — shown in a "Counted in Card" column."""
import io
import uuid

from openpyxl import load_workbook

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.test_team_productivity_reassigned_attendance import _run, ROOT


def test_leaving_a_stage_closes_its_open_workids():
    sfx = uuid.uuid4().hex[:4].upper()
    out = _run(f"""
import asyncio, sys, uuid
from datetime import datetime, timedelta
sys.path.insert(0, r"{ROOT}")
import services.stage_wo_autoclose, services.pna_autoclear  # noqa: F401  (loaded by main.py)
from sqlalchemy import select, text
from database import AsyncSessionLocal
from models.device import Device, DeviceStage as S
from models.work_order import WorkOrder
from models.pna_part import DevicePNAPart
async def main():
    ids = []
    async with AsyncSessionLocal() as db:
        lot = (await db.execute(text("select id from lots where is_trashed is not true limit 1"))).scalar()
        a = Device(id=uuid.uuid4(), barcode="SLA{sfx}", lot_id=lot, current_stage=S.qc_check)
        b = Device(id=uuid.uuid4(), barcode="SLB{sfx}", lot_id=lot, current_stage=S.l1)
        c = Device(id=uuid.uuid4(), barcode="SLC{sfx}", lot_id=lot, current_stage=S.l1)
        db.add_all([a, b, c]); await db.flush()
        ids = [a.id, b.id, c.id]
        t = datetime(2026, 7, 20, 10, 0)
        db.add_all([
            WorkOrder(work_id="STRS-A1{sfx}", device_id=a.id, barcode=a.barcode, stage="qc", status="pending", created_at=t),
            WorkOrder(work_id="STRS-A2{sfx}", device_id=a.id, barcode=a.barcode, stage="qc", status="pending",
                      created_at=t + timedelta(minutes=1)),
            WorkOrder(work_id="SLB1{sfx}", device_id=b.id, barcode=b.barcode, stage="l1", status="in_progress", created_at=t),
            WorkOrder(work_id="SLC1{sfx}", device_id=c.id, barcode=c.barcode, stage="l1", status="in_progress", created_at=t),
        ])
        db.add(DevicePNAPart(device_id=c.id, barcode=c.barcode, part_name="Bezel", is_active=True))
        await db.commit()
    try:
        async with AsyncSessionLocal() as db:
            a, b, c = [await db.get(Device, i) for i in ids]
            a.current_stage = S.cosmetic_received      # left Stress some other way
            b.current_stage = S.l3                     # Request L3/L4: L1/L2 WorkID stays open
            c.current_stage = S.scrap_for_sale         # left L1/L2 to Scrap for Sale
            await db.commit()
        async with AsyncSessionLocal() as db:
            st = dict((await db.execute(select(WorkOrder.work_id, WorkOrder.status)
                       .where(WorkOrder.device_id.in_(ids)))).all())
            pna = (await db.execute(select(DevicePNAPart.is_active).where(DevicePNAPart.device_id == ids[2]))).scalar()
            print(st["STRS-A2{sfx}"], st["STRS-A1{sfx}"], st["SLB1{sfx}"], st["SLC1{sfx}"], pna)
    finally:
        async with AsyncSessionLocal() as db:
            for tb in ("work_orders", "device_pna_parts", "device_location_logs", "stage_movements"):
                await db.execute(text(f"delete from {{tb}} where device_id in (select id from devices where barcode like 'SL_{sfx}')"))
            await db.execute(text("delete from devices where barcode like 'SL_{sfx}'"))
            await db.commit()
asyncio.run(main())
""")
    assert out.splitlines()[-1] == "completed reassigned in_progress completed False", out


def test_cards_count_a_tag_once_per_stage_staff_keeps_every_visit(app_client, make_user):  # noqa: F811
    """2026-12-04 (Pankaj): a tag back on L1/L2 the next day, done by another
    engineer — the card and Stage Summary count it once, the Staff Summary
    credits both engineers, Tag Summary's L1/L2 column shows Pass."""
    sfx = uuid.uuid4().hex[:5].upper()
    bc = f"TPDD{sfx}"
    _run(f"""
import asyncio, sys, uuid
from datetime import datetime
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import select, text
from database import AsyncSessionLocal
from models.user import User
from models.device import Device, DeviceStage as S, StageMovement
from models.work_order import WorkOrder
async def main():
    async with AsyncSessionLocal() as db:
        us = (await db.execute(select(User).where(User.role != "admin").order_by(User.username).limit(2))).scalars().all()
        lot = (await db.execute(text("select id from lots where is_trashed is not true limit 1"))).scalar()
        d = Device(id=uuid.uuid4(), barcode="{bc}", lot_id=lot, current_stage=S.cosmetic_received)
        db.add(d); await db.flush()
        for n, day, u in ((1, 21, us[0]), (2, 22, us[1])):   # L1/L2 done on two days, two engineers
            db.add(WorkOrder(work_id=f"TPD{{n}}{sfx}", device_id=d.id, barcode="{bc}", stage="l1",
                             status="completed", created_at=datetime(2026, 7, day, 10, 0),
                             assigned_at=datetime(2026, 7, day, 10, 0), completed_at=datetime(2026, 7, day, 10, 30),
                             assigned_user_id=u.id, assigned_username=u.username, assigned_name=u.full_name))
            db.add(StageMovement(device_id=d.id, from_stage=S.l1, to_stage=S.qc_check,
                                 moved_at=datetime(2026, 7, day, 10, 30), moved_by=u.username))
        await db.commit()
asyncio.run(main())
""")
    try:
        a, p = make_user("admin")
        _login(app_client, a, p)
        import re
        q = f"tag={bc}&work_from=2026-07-21&work_to=2026-07-22&exclude_admin="
        html = app_client.get(f"/workid-status?{q}").text
        card = html.split('data-group="l1l2"', 1)[1].split('data-group="l3l4"', 1)[0]
        got = dict((k, int(v)) for v, k in re.findall(r'data-server="(\d+)">\d+</span><span class="oxt-mlabel">([^<]+)', card))
        assert sum(v for k, v in got.items() if k not in ("Pending", "Started", "Moved", "Scrap")) == 1, got
        r = app_client.get(f"/workid-status/export?{q}")
        assert r.status_code == 200
        wb = load_workbook(io.BytesIO(r.content))
        ws = wb["All Tags with Repeats"]
        head = [c.value for c in ws[1]]
        assert head[-1] == "Counted in Card"
        rows = [list(x) for x in ws.iter_rows(min_row=2, values_only=True) if x[0] == bc]
        assert len(rows) == 2 and sorted(r[-1] or "" for r in rows) == ["", "Pass"]
        stage = [list(x) for x in wb["Stage Summary"].iter_rows(min_row=2, values_only=True) if x[0] == "L1/L2"]
        assert sum(x[3] for x in stage) == 1, stage
        staff = [list(x) for x in wb["Staff Summary"].iter_rows(min_row=2, values_only=True) if x[1] == "L1/L2"]
        # 2026-12-11 (Pankaj): the Staff Summary credits only the engineer who gave
        # the tag its final result, so it adds up to the Stage Summary.
        assert sum(x[3] for x in staff) == 1 and len(staff) == 1, staff
        assert [c.value for c in wb["Staff Summary"][1]][-1] == "Total Quantity"
        assert all(x[5] == x[3] + x[4] for x in staff)
        ts = wb["Tag Summary"]
        th = [c.value for c in ts[1]]
        mine = [list(x) for x in ts.iter_rows(min_row=2, values_only=True) if x[0] == bc]
        assert len(mine) == 1 and mine[0][th.index("L1/L2")] == "Pass", (th, mine)
    finally:
        _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        await db.execute(text("delete from work_orders where barcode = '{bc}'"))
        await db.execute(text("delete from stage_movements where device_id in (select id from devices where barcode = '{bc}')"))
        await db.execute(text("delete from devices where barcode = '{bc}'"))
        await db.commit()
asyncio.run(main())
""")


def test_staff_summary_keeps_two_staff_with_the_same_full_name_apart(app_client, make_user):  # noqa: F811
    """2026-12-14 (Pankaj): two logins with the same full name were added
    together as one engineer — the Staff Summary is now keyed by username and
    adds the username to tell them apart."""
    sfx = uuid.uuid4().hex[:5].upper()
    bcs = [f"TPSN{n}{sfx}" for n in (1, 2)]
    out = _run(f"""
import asyncio, sys, uuid
from datetime import datetime
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import select, text
from database import AsyncSessionLocal
from models.user import User
from models.device import Device, DeviceStage as S, StageMovement
from models.work_order import WorkOrder
async def main():
    async with AsyncSessionLocal() as db:
        us = (await db.execute(select(User).where(User.role != "admin").order_by(User.username).limit(2))).scalars().all()
        for u in us:
            u.full_name = "Same Name {sfx}"
        lot = (await db.execute(text("select id from lots where is_trashed is not true limit 1"))).scalar()
        for n, (bc, u) in enumerate(zip({bcs!r}, us)):
            d = Device(id=uuid.uuid4(), barcode=bc, lot_id=lot, current_stage=S.qc_check)
            db.add(d); await db.flush()
            db.add(WorkOrder(work_id=f"TPSN{{n}}{sfx}", device_id=d.id, barcode=bc, stage="l1",
                             status="completed", created_at=datetime(2026, 7, 21, 10, 0),
                             assigned_at=datetime(2026, 7, 21, 10, 0), completed_at=datetime(2026, 7, 21, 10, 30),
                             assigned_user_id=u.id, assigned_username=u.username, assigned_name=u.full_name))
            db.add(StageMovement(device_id=d.id, from_stage=S.l1, to_stage=S.qc_check,
                                 moved_at=datetime(2026, 7, 21, 10, 30), moved_by=u.username))
        await db.commit()
        print(",".join(u.username for u in us))
asyncio.run(main())
""")
    users = out.strip().splitlines()[-1].split(",")
    try:
        a, p = make_user("admin")
        _login(app_client, a, p)
        r = app_client.get(f"/workid-status/export?tag=TPSN&work_from=2026-07-21&work_to=2026-07-21&exclude_admin=")
        assert r.status_code == 200
        wb = load_workbook(io.BytesIO(r.content))
        staff = [list(x) for x in wb["Staff Summary"].iter_rows(min_row=2, values_only=True)
                 if x[1] == "L1/L2" and str(x[0] or "").startswith(f"Same Name {sfx}")]
        assert sorted(x[0] for x in staff) == sorted(f"Same Name {sfx} ({u})" for u in users), staff
        assert all(x[3] == 1 for x in staff), staff
    finally:
        _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        for bc in {bcs!r}:
            await db.execute(text("delete from work_orders where barcode = :b"), {{"b": bc}})
            await db.execute(text("delete from stage_movements where device_id in (select id from devices where barcode = :b)"), {{"b": bc}})
            await db.execute(text("delete from devices where barcode = :b"), {{"b": bc}})
        await db.execute(text("update users set full_name = 'IQC Test User' where full_name = 'Same Name {sfx}'"))
        await db.commit()
asyncio.run(main())
""")
