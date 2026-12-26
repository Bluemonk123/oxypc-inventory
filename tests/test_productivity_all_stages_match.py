"""Team Productivity (2026-12-26, Pankaj): for every single day and every range, each
stage card's Pass / Fail on the page = All Tags = Stage Summary = Staff Summary, and
no Completed Date falls outside the dates — also when the range has more WorkIDs than
the page table loads (MAIN_ROW_CAP), where the cards are counted in SQL."""
import pathlib
import re
import subprocess
import sys
import uuid
from datetime import date, datetime

import pytest

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.workid_helpers import export_sheet

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)
CARDS = [("l1l2", "L1/L2"), ("l3l4", "L3/L4"), ("stress", "Stress"), ("cosmetic", "Cosmetic"), ("final_qc", "Final QC"), ("returned", "Returned")]


def _run(src):
    r = subprocess.run([sys.executable, "-c", src], capture_output=True, text=True, cwd=ROOT, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]


@pytest.fixture
def tags(app_client):
    T = f"PAS{uuid.uuid4().hex[:6].upper()}"
    _run(f"""
import asyncio, sys, uuid
from datetime import datetime
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
from models.device import Device, DeviceStage as S, StageMovement
from models.work_order import WorkOrder
at = lambda d, h: datetime(2026, 9, d, h, 0)
CODE = {{S.l1: "l1", S.l3: "l3", S.qc_check: "strs", S.cosmetic_received: "recv", S.water_sanding: "water", S.final_qc: "fqc", S.rma: "rma"}}
L1, L3, Q, R, W, F, X = S.l1, S.l3, S.qc_check, S.cosmetic_received, S.water_sanding, S.final_qc, S.rma
# (stage, day, hour) the tag arrives; the last one is where it stays
TAGS = {{
  "A": [(L1,20,9),(Q,20,15),(R,21,10),(W,21,12),(F,22,11),(S.ready_to_sale,22,16)],                       # clean run
  "B": [(L1,20,9),(Q,21,9),(L1,21,15),(Q,22,10),(R,22,15),(W,23,9),(F,24,10),(S.ready_to_sale,25,10)],      # Stress fail, then pass
  "C": [(L1,20,9),(L3,20,12),(L1,22,9),(Q,22,15),(R,23,9),(L1,24,9),(Q,24,12),(R,24,15),(W,25,9),(F,25,15),(S.ready_to_sale,26,9)],   # Cosmetic fail, then pass
  "D": [(Q,20,9),(R,20,12),(W,20,15),(F,21,10),(L1,22,10),(Q,23,10),(R,23,12),(W,24,9),(F,24,15),(S.ready_to_sale,25,12)],   # Final QC fail, then pass
  "E": [(X,20,9),(S.ready_to_sale,23,10)],                                                                # Returned
  "F": [(L1,21,9),(Q,25,15)],
}}
async def main():
    async with AsyncSessionLocal() as db:
        lot = (await db.execute(text("select id from lots limit 1"))).scalar()
        for x, path in TAGS.items():
            d = Device(id=uuid.uuid4(), barcode="{T}" + x, lot_id=lot, current_stage=path[-1][0])
            db.add(d); await db.flush()
            prev = S.iqc
            for n, (st, dd, hh) in enumerate(path):
                db.add(StageMovement(device_id=d.id, from_stage=prev, to_stage=st, moved_at=at(dd, hh), moved_by="pas_sup")); prev = st
                if st in CODE:
                    nx = path[n + 1] if n + 1 < len(path) else None
                    db.add(WorkOrder(work_id=f"W{T}{{x}}{{n}}", device_id=d.id, barcode="{T}" + x, stage=CODE[st],
                                     status="completed" if nx else "in_progress", created_at=at(dd, hh), assigned_at=at(dd, hh),
                                     completed_at=at(nx[1], nx[2]) if nx else None, assigned_username="pas_" + CODE[st], assigned_name="pas_" + CODE[st]))
        await db.commit()
asyncio.run(main())
""")
    yield T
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


@pytest.mark.parametrize("cap", [3000, 1])
def test_page_and_sheet_agree(app_client, make_user, tags, monkeypatch, cap):  # noqa: F811
    import routers.workid_status as ws
    monkeypatch.setattr(ws, "MAIN_ROW_CAP", cap)
    u, p = make_user("admin")
    _login(app_client, u, p)
    bad, seen = [], {}
    for lo in range(19, 28):
        for hi in range(lo, 28):
            q = f"tag={tags}&work_from=2026-09-{lo}&work_to=2026-09-{hi}"
            html = app_client.get(f"/workid-status?{q}").text
            x = app_client.get(f"/workid-status/export?{q}").content
            al, ts, st, sf = (export_sheet(x, n) for n in ("All Tags", "Tags of Stages", "Stage Summary", "Staff Summary"))
            iS, iG = al[0].index("Status"), al[0].index("Stage")
            for key, lbl in CARDS:
                part = html.split(f'data-group="{key}"', 1)[1].split('data-group="', 1)[0]
                c = dict((k, int(v)) for v, k in re.findall(r'data-server="(\d+)">\d+</span><span class="oxt-mlabel">([^<]+)', part))
                card = (c.get("Pass", c.get("Completed", 0)), c.get("Fail", 0) + c.get("Scrap", 0))
                stage = tuple(sum(r[i] for r in st if r[0] == lbl) for i in (3, 4))
                staff = tuple(sum(r[i] for r in sf if r[1] == lbl) for i in (3, 4))
                tos = tuple(sum(v in str(r[ts[0].index(lbl)] or "") for r in ts[1:]) for v in ("Pass", "Fail"))
                if not card == stage == staff == tos:
                    bad.append((lo, hi, lbl, "card", card, "stage", stage, "staff", staff, "tags", tos))
                seen[lbl] = tuple(max(a, b) for a, b in zip(seen.get(lbl, (0, 0)), card))
            for sh in (al, ts):
                i = sh[0].index("Completed Date")
                for r in sh[1:]:
                    if isinstance(r[i], (date, datetime)) and not lo <= r[i].day <= hi:
                        bad.append((lo, hi, "date outside", r[:10]))
    print("SEEN", seen)
    assert not bad, (len(bad), bad[:12])
