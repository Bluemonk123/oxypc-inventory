"""Row side panel on L1/L2, L3/L4 and RMA Devices (2026-12-01, Pankaj).

- /repair/panel-data shows only the tag's current cycle (after its last sale);
- the Parts Requested bin cancels a request not yet handed over, and refuses
  a handed-over one;
- /devices/<tag>?from=panel is the embed Parts Consumption page;
- Part Master rows count only for the tag's own make / model (fits_model)."""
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


def test_fits_model():
    sys.path.insert(0, ROOT)
    from services.parts_stock import fits_model as f
    assert f("HP", "840G6", "HP", "EliteBook 840 G6")
    assert f("HP", "1030 G7", "HP", "EliteBook x360 1030 G7")
    assert f("Lenovo", "T14 Gen1", "Lenovo", "ThinkPad T14 Gen 1")
    assert f("", "840G6", "HP", "EliteBook 840 G6")              # no make on the part: model decides
    assert not f("HP", "840G5", "HP", "EliteBook 840 G6")
    assert not f("HP", "440G1", "HP", "ProBook 8440G1")
    assert not f("HP", "840G6", "Dell", "EliteBook 840 G6")
    assert not f("HP", "", "HP", "EliteBook 840 G6")


def test_panel_current_cycle_and_bin(app_client, make_user):  # noqa: F811
    sfx = uuid.uuid4().hex[:6].upper()
    tag = f"RSP{sfx}"
    out = _run(f"""
import asyncio, sys, uuid
from datetime import datetime
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
from models.device import Device, DeviceStage, StageMovement
from models.pna_part import DevicePNAPart
from models.part_request import PartRequest
async def main():
    async with AsyncSessionLocal() as db:
        lot = (await db.execute(text("select id from lots limit 1"))).scalar()
        d = Device(id=uuid.uuid4(), barcode="{tag}", lot_id=lot, current_stage=DeviceStage.l1,
                   brand="HP", model="EliteBook 840 G6")
        db.add(d); await db.flush()
        db.add(StageMovement(device_id=d.id, from_stage=DeviceStage.ready_to_sale, to_stage=DeviceStage.sold,
                             moved_at=datetime(2026, 11, 10, 10, 0), moved_by="t"))
        db.add(StageMovement(device_id=d.id, from_stage=DeviceStage.qc_check, to_stage=DeviceStage.l1,
                             moved_at=datetime(2026, 11, 5, 10, 0), moved_by="old", notes="Stress Test Failed — old"))
        db.add(StageMovement(device_id=d.id, from_stage=DeviceStage.qc_check, to_stage=DeviceStage.l1,
                             moved_at=datetime(2026, 11, 20, 10, 0), moved_by="new", notes="Stress Test Failed — new"))
        db.add(DevicePNAPart(device_id=d.id, barcode="{tag}", part_name="Battery", marked_by="old",
                             marked_at=datetime(2026, 11, 1, 9, 0), is_active=True))
        db.add(DevicePNAPart(device_id=d.id, barcode="{tag}", part_name="Keyboard", marked_by="new",
                             marked_at=datetime(2026, 11, 21, 9, 0), is_active=True))
        old = PartRequest(id=uuid.uuid4(), device_id=d.id, barcode="{tag}", part_name="Old RAM", status="received",
                          qty_requested=1, qty_handed_over=1, created_at=datetime(2026, 11, 2, 9, 0))
        new = PartRequest(id=uuid.uuid4(), device_id=d.id, barcode="{tag}", part_name="SSD", status="requested",
                          qty_requested=1, created_at=datetime(2026, 11, 22, 9, 0))
        ho = PartRequest(id=uuid.uuid4(), device_id=d.id, barcode="{tag}", part_name="Hinge", status="handed_over",
                         qty_requested=1, qty_handed_over=1, created_at=datetime(2026, 11, 22, 9, 30))
        db.add_all([old, new, ho]); await db.commit()
        print(d.id, new.id, ho.id)
asyncio.run(main())
""")
    did, new_id, ho_id = out.split()[-3:]
    try:
        u, p = make_user("admin")
        _login(app_client, u, p)
        d = app_client.get(f"/repair/panel-data?device_id={did}&page=l1").json()
        assert d["barcode"] == tag and d["stage"] and d["sold_at"].startswith("10 Nov 2026")
        assert [x["part_name"] for x in d["pna"]] == ["Keyboard"]                 # marked after the sale only
        assert sorted(x["part_name"] for x in d["requests"]) == ["Hinge", "SSD"]   # raised after the sale only
        assert [x["note"] for x in d["fails"]] == ["Stress Test Failed — new"]
        can = {x["part_name"]: (x["can_remove"], x["can_verify"]) for x in d["requests"]}
        assert can == {"SSD": (True, False), "Hinge": (False, True)}
        csrf = app_client.cookies.get("csrf_token")
        r = app_client.post("/repair/panel/cancel-request", data={"req_id": ho_id, "csrf_token": csrf})
        assert r.status_code == 400                                               # handed over: kept
        r = app_client.post("/repair/panel/cancel-request", data={"req_id": new_id, "csrf_token": csrf})
        assert r.status_code == 200 and r.json()["ok"]
        d = app_client.get(f"/repair/panel-data?device_id={did}&page=l1").json()
        assert [x["part_name"] for x in d["requests"]] == ["Hinge"]
        page = app_client.get(f"/devices/{tag}?from=panel")
        assert page.status_code == 200 and 'class="dd-panel"' in page.text and "oxParts" in page.text
        assert 'id="sidebar"' not in page.text                                   # embed page, no sidebar
        assert 'id="sidebar"' in app_client.get(f"/devices/{tag}").text
    finally:
        _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        ids = "select id from devices where barcode = :t"
        for t in ("stage_movements", "device_pna_parts", "part_requests", "work_orders"):
            await db.execute(text(f"delete from {{t}} where device_id in ({{ids}})"), {{"t": "{tag}"}})
        await db.execute(text("delete from devices where barcode = :t"), {{"t": "{tag}"}})
        await db.commit()
asyncio.run(main())
""")
