"""2026-09-19: L1/L2 <-> L3/L4 hand-off now moves Device.current_stage, not
just the l1l2_status/l34_status display columns.

Previously request_l3l4 / l3l4_complete / l3l4_scrap left current_stage
untouched (see the docstring in test_workid_status_l3l4_stage_and_multiselect.py
for the old, deliberate rationale). That meant a tag "Requested to L3/L4"
never actually left /repair/l1's query (Device.current_stage ==
DeviceStage.l1), so the row stayed visible showing a stale Status badge and
offered a "Start Repair" button it had no business offering while the tag
was genuinely out at the L3/L4 bench.

Fixed:
 - request_l3l4 moves the device to DeviceStage.l3 -> row drops out of
   /repair/l1 (query-level hide, no template change needed).
 - l3l4_complete moves it back to DeviceStage.l1 -> row reappears with
   Status "Returned from L3/L4" and L3/L4 Status "Completed".
 - l3l4_scrap also moves it back to DeviceStage.l1, so the existing
   "Back to Inventory" button (repair/l1.html, branches on l34_status) stays
   reachable -- that button only ever lived on the L1/L2 page.
 - Each transition writes a StageMovement (Tag Asset History), matching the
   convention used by every other stage-changing action in this router.
"""
import pathlib
import subprocess
import sys
import uuid

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)


def _run(src):
    r = subprocess.run([sys.executable, "-c", src], capture_output=True, text=True, cwd=ROOT, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f"subprocess failed:\n{r.stdout}\n{r.stderr}")
    return r.stdout.strip()


def _seed_device_in_repair(barcode):
    """A device at L1, Repair Started -- the state Request to L3/L4 is
    actually raised from in the UI."""
    return _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import select
from database import AsyncSessionLocal
from models.lot import Lot
from models.device import Device, DeviceStage

async def main():
    async with AsyncSessionLocal() as db:
        lot = (await db.execute(select(Lot).limit(1))).scalars().first()
        dev = Device(barcode="{barcode}", lot_id=lot.id, brand="ITestBrand", model="ITestModel",
                     current_stage=DeviceStage.l1, l1l2_status="Repair Started")
        db.add(dev)
        await db.commit()
        print(dev.id)

asyncio.run(main())
""")


def _device_stage(device_id):
    return _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import select
from database import AsyncSessionLocal
from models.device import Device

async def main():
    async with AsyncSessionLocal() as db:
        dev = (await db.execute(select(Device).where(Device.id == "{device_id}"))).scalar_one()
        print(dev.current_stage.value)

asyncio.run(main())
""")


def _cleanup(barcode):
    _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import select
from database import AsyncSessionLocal
from models.device import Device, StageMovement
from models.work_order import WorkOrder

async def main():
    async with AsyncSessionLocal() as db:
        dev = (await db.execute(select(Device).where(Device.barcode == "{barcode}"))).scalar_one_or_none()
        if dev:
            for wo in (await db.execute(select(WorkOrder).where(WorkOrder.device_id == dev.id))).scalars().all():
                await db.delete(wo)
            for mv in (await db.execute(select(StageMovement).where(StageMovement.device_id == dev.id))).scalars().all():
                await db.delete(mv)
            await db.delete(dev)
        await db.commit()

asyncio.run(main())
""")


def test_request_l3l4_moves_device_to_l3_and_hides_row_from_l1_page(app_client, make_user):  # noqa: F811
    suffix = uuid.uuid4().hex[:6]
    barcode = f"ITL3MV{suffix}"
    device_id = _seed_device_in_repair(barcode)
    try:
        admin_user, admin_pass = make_user("admin")
        l3_username, _ = make_user("l3_engineer")
        _login(app_client, admin_user, admin_pass)
        csrf = app_client.cookies.get("csrf_token") or "dummy"

        # Visible before the request
        assert barcode in app_client.get("/repair/l1", follow_redirects=True).text

        r = app_client.post("/repair/request-l3l4", data={
            "csrf_token": csrf, "device_id": device_id,
            "assigned_l3l4_username": l3_username,
        }, follow_redirects=False)
        assert r.status_code == 302, r.text

        assert _device_stage(device_id) == "l3"
        assert barcode not in app_client.get("/repair/l1", follow_redirects=True).text
    finally:
        _cleanup(barcode)


def test_l3l4_complete_moves_device_back_to_l1_and_row_reappears(app_client, make_user):  # noqa: F811
    suffix = uuid.uuid4().hex[:6]
    barcode = f"ITL3CMP{suffix}"
    device_id = _seed_device_in_repair(barcode)
    try:
        admin_user, admin_pass = make_user("admin")
        l3_username, _ = make_user("l3_engineer")
        _login(app_client, admin_user, admin_pass)
        csrf = app_client.cookies.get("csrf_token") or "dummy"

        app_client.post("/repair/request-l3l4", data={
            "csrf_token": csrf, "device_id": device_id,
            "assigned_l3l4_username": l3_username,
        })
        assert _device_stage(device_id) == "l3"

        r = app_client.post("/repair/l3l4-complete", data={
            "csrf_token": csrf, "device_id": device_id,
        }, follow_redirects=False)
        assert r.status_code == 302, r.text

        assert _device_stage(device_id) == "l1"
        html = app_client.get("/repair/l1", follow_redirects=True).text
        assert barcode in html
        assert "Returned from L3/L4" in html
    finally:
        _cleanup(barcode)


def test_l3l4_scrap_moves_device_back_to_l1_so_back_to_inventory_shows(app_client, make_user):  # noqa: F811
    suffix = uuid.uuid4().hex[:6]
    barcode = f"ITL3SCR{suffix}"
    device_id = _seed_device_in_repair(barcode)
    try:
        admin_user, admin_pass = make_user("admin")
        l3_username, _ = make_user("l3_engineer")
        _login(app_client, admin_user, admin_pass)
        csrf = app_client.cookies.get("csrf_token") or "dummy"

        app_client.post("/repair/request-l3l4", data={
            "csrf_token": csrf, "device_id": device_id,
            "assigned_l3l4_username": l3_username,
        })
        assert _device_stage(device_id) == "l3"

        # Scrap Reason (2026-10-28) is required and must be a Master Data
        # "repair_scrap_reason" value; Notes are optional.
        reason = f"IT Reason {suffix}"
        _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from database import AsyncSessionLocal
from models.master import MasterData
async def main():
    async with AsyncSessionLocal() as db:
        db.add(MasterData(category="repair_scrap_reason", value="{reason}", display_order=999))
        await db.commit()
asyncio.run(main())
""")
        html = app_client.get("/repair/l3l4", follow_redirects=True).text
        assert 'name="scrap_reason"' in html and 'name="scrap_notes"' in html

        r = app_client.post("/repair/l3l4-scrap", data={
            "csrf_token": csrf, "device_id": device_id, "scrap_type": "Normal Scrap",
        }, follow_redirects=False)
        assert r.status_code == 302 and "error=" in r.headers["location"]
        assert _device_stage(device_id) == "l3"            # nothing done without a reason

        r = app_client.post("/repair/l3l4-scrap", data={
            "csrf_token": csrf, "device_id": device_id, "scrap_type": "Normal Scrap",
            "scrap_reason": reason, "scrap_notes": "board  cracked",
        }, follow_redirects=False)
        assert r.status_code == 302, r.text
        assert "error=" not in r.headers["location"]

        assert _device_stage(device_id) == "l1"
        html = app_client.get("/repair/l1", follow_redirects=True).text
        # L1/L2 rows are sent as JSON since 2026-12-10 (tests/page_rows.py)
        from tests.page_rows import row_by_attr
        found = row_by_attr(html, "l1Table", "data-device-id", device_id)
        assert found, "tag not on the L1/L2 page"
        # Not picked yet: Pick This in place of the action buttons (2026-12-04)
        last = found[1][-1][1]
        assert "Pick This" in last and "Send to Scrap" not in last
        app_client.post("/repair/l1/pick", data={"csrf_token": csrf, "device_id": device_id}, follow_redirects=False)
        html = app_client.get("/repair/l1", follow_redirects=True).text
        found = row_by_attr(html, "l1Table", "data-device-id", device_id)
        row = "".join(h for _a, h in found[1]) if found else ""
        assert "Send to Scrap" in row   # renamed 2026-12-04
        note = _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        print((await db.execute(text("select notes from stage_movements where device_id = :d and notes like 'L3/L4 Normal Scrap%'"), {{"d": "{device_id}"}})).scalar())
asyncio.run(main())
""")
        assert note == f"L3/L4 Normal Scrap — returned to L1/L2 — Reason: {reason} — Notes: board cracked"
    finally:
        _cleanup(barcode)
        _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        await db.execute(text("delete from master_data where category = 'repair_scrap_reason' and value like 'IT Reason %'"))
        await db.commit()
asyncio.run(main())
""")


def test_request_l3l4_writes_stage_movement_visible_in_asset_history(app_client, make_user):  # noqa: F811
    suffix = uuid.uuid4().hex[:6]
    barcode = f"ITL3HIST{suffix}"
    device_id = _seed_device_in_repair(barcode)
    try:
        admin_user, admin_pass = make_user("admin")
        l3_username, _ = make_user("l3_engineer")
        _login(app_client, admin_user, admin_pass)
        csrf = app_client.cookies.get("csrf_token") or "dummy"

        app_client.post("/repair/request-l3l4", data={
            "csrf_token": csrf, "device_id": device_id,
            "assigned_l3l4_username": l3_username,
        })

        hist = app_client.get(f"/devices/api/asset-history?barcode={barcode}").json()
        assert hist["found"] is True
        assert any("Requested to L3/L4" in (mv.get("notes") or "") for mv in hist["movements"])
    finally:
        _cleanup(barcode)


def test_manual_move_off_l3_closes_orphaned_l3l4_workorder(app_client, make_user):  # noqa: F811
    """routers/repair.py's generic Manual Stage Movement tool (/repair/move,
    admin-only) is the one other path that can take a device off L3 without
    going through l3l4_complete/l3l4_scrap -- the only two places that used
    to close an open "L3L4-" WorkOrder. Without this, the WorkOrder is
    orphaned: still open, still showing on /repair/l3l4 and counted in
    Production Manager's "Total Tags in L3/L4" tile's underlying query, even
    though the device has moved to an unrelated stage. Found via 17 real
    production tags in exactly this state (2026-09-19)."""
    suffix = uuid.uuid4().hex[:6]
    barcode = f"ITL3ORPH{suffix}"
    device_id = _seed_device_in_repair(barcode)
    try:
        admin_user, admin_pass = make_user("admin")
        l3_username, _ = make_user("l3_engineer")
        _login(app_client, admin_user, admin_pass)
        csrf = app_client.cookies.get("csrf_token") or "dummy"

        app_client.post("/repair/request-l3l4", data={
            "csrf_token": csrf, "device_id": device_id,
            "assigned_l3l4_username": l3_username,
        })
        assert _device_stage(device_id) == "l3"

        r = app_client.post("/repair/move", data={
            "csrf_token": csrf, "barcode": barcode, "to_stage": "qc_check",
        }, follow_redirects=False)
        assert r.status_code == 302, r.text

        wo_status = _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import select
from database import AsyncSessionLocal
from models.work_order import WorkOrder

async def main():
    async with AsyncSessionLocal() as db:
        wo = (await db.execute(select(WorkOrder).where(
            WorkOrder.device_id == "{device_id}", WorkOrder.work_id.like("L3L4-%")
        ))).scalars().first()
        print(wo.status if wo else "NONE")

asyncio.run(main())
""")
        # A manual move takes the tag off its L3/L4 engineer: closed as
        # "reassigned" since 2026-10-23 (not counted as their finished work).
        assert wo_status == "reassigned"
    finally:
        _cleanup(barcode)
