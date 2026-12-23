"""Top-bar Complaint button (2026-12-23): any signed-in user; tag -> TRC
Production with its location kept; Complaint badge until Ready to Sale."""
import uuid

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.test_parts_crate_rows import ROOT, _run, _sql


def _mk(code, stage):
    _run(f"""
import asyncio, sys, uuid
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import select
from database import AsyncSessionLocal
from models.device import Device, DeviceStage
from models.lot import Lot
from models.location import StorageLocation, ZoneType
async def main():
    async with AsyncSessionLocal() as db:
        lot = (await db.execute(select(Lot).limit(1))).scalar_one()
        loc = (await db.execute(select(StorageLocation).where(StorageLocation.zone == ZoneType.showroom).limit(1))).scalar_one_or_none()
        db.add(Device(id=uuid.uuid4(), barcode="{code}", lot_id=lot.id, brand="Dell", model="Latitude 5400",
                      current_stage=DeviceStage.{stage}, is_active=True, location_id=loc.id if loc else None))
        await db.commit()
asyncio.run(main())
""")


def test_complaint_moves_tag_keeps_location_and_shows_badge(app_client, make_user):  # noqa: F811
    a, sold = "ITCM" + uuid.uuid4().hex[:8].upper(), "ITCS" + uuid.uuid4().hex[:8].upper()
    who, pw = make_user("l1_engineer")                   # no permission needed
    admin, apw = make_user("admin")
    try:
        _mk(a, "ready_to_sale")
        _mk(sold, "sold")
        did = _sql(f"select id from devices where barcode = '{a}'")
        loc = _sql(f"select coalesce(location_id::text, '') from devices where barcode = '{a}'")
        _login(app_client, who, pw)
        page = app_client.get("/repair/l1").text
        assert 'id="tbComplaintBtn"' in page and 'id="complaintModal"' in page
        app_client.cookies.set("csrf_token", "t")

        def add(**f):
            return app_client.post("/complaints/add", data={"csrf_token": "t", **f})
        assert add(barcode=a, reason="").status_code == 400
        assert add(barcode="NOPE-XX", reason="Hardware").status_code == 404
        app_client.post("/complaints/add", data={"barcode": a, "reason": "Hardware"})      # no CSRF token: refused
        assert _sql(f"select current_stage from devices where barcode = '{a}'") == "ready_to_sale"
        r = add(barcode=sold, reason="Hardware")
        assert r.status_code == 400 and "Customer Return" in r.json()["error"]
        assert _sql(f"select current_stage from devices where barcode = '{sold}'") == "sold"

        r = add(barcode=a.lower(), reason="Hardware", notes="Screen <b>flickers</b>")
        assert r.json() == {"ok": True, "tag": a, "moved": True}
        assert _sql(f"select current_stage from devices where barcode = '{a}'") == "trc_production"
        assert _sql(f"select coalesce(location_id::text, '') from devices where barcode = '{a}'") == loc
        assert _sql(f"select count(*) from device_location_logs where device_id = '{did}'") == "0"
        assert _sql(f"select note_type || '|' || category || '|' || note_text || '|' || stage || '|' || written_by from notes_history "
                    f"where device_id = '{did}'") == f"Complaint|Hardware|Screen <b>flickers</b>|ready_to_sale|{who}"
        assert "Complaint — Hardware" in _sql(f"select notes from stage_movements where device_id = '{did}' and to_stage = 'trc_production'")
        assert add(barcode=a, reason="Software").json()["moved"] is False       # already there: recorded only

        app_client.cookies.clear()
        _login(app_client, admin, apw)
        d = app_client.get(f"/devices/{a}").text
        assert 'text-warning-emphasis">Complaint</span>' in d and "<b>flickers</b>" not in d
        assert 'text-warning-emphasis">Complaint</span>' in app_client.get("/trc-production").text
        _sql(f"insert into stage_movements (id, device_id, from_stage, to_stage, moved_at) values "
             f"('{uuid.uuid4()}', '{did}', 'final_qc', 'ready_to_sale', now() at time zone 'Asia/Kolkata' + interval '1 minute')")
        assert 'text-warning-emphasis">Complaint</span>' not in app_client.get(f"/devices/{a}").text   # repaired: badge gone
    finally:
        for bc in (a, sold):
            for t in ("notes_history", "stage_movements", "device_location_logs", "iqc_snapshots", "work_orders"):
                _sql(f"delete from {t} where device_id in (select id from devices where barcode = '{bc}')")
            _sql(f"delete from devices where barcode = '{bc}'")


def test_allocation_table_complaint_filter_and_row_change_stage(app_client, make_user):  # noqa: F811
    """Production Manager's Tag Number Allocation: Complaint checkbox filter; each
    row opens Change Stage with its own tag (was Assign)."""
    a = "ITCM" + uuid.uuid4().hex[:8].upper()
    admin, apw = make_user("admin")
    try:
        _mk(a, "trc_production")
        _login(app_client, admin, apw)

        def row():
            page = app_client.get("/trc-production").text
            i = page.index(f'data-tag="{a}"')
            return page, page[page.rindex("<tr", 0, i):page.index("</tr>", i)]
        page, tr = row()
        assert 'id="trcComplaintFilter"' in page and 'data-complaint="0"' in tr
        assert 'data-on-click="trcRowChangeStage"' in tr and "Assign" not in tr
        app_client.cookies.set("csrf_token", "t")
        assert app_client.post("/complaints/add", data={"csrf_token": "t", "barcode": a, "reason": "Cosmetic"}).json()["ok"]
        assert 'data-complaint="1"' in row()[1]
    finally:
        for t in ("notes_history", "stage_movements", "device_location_logs", "work_orders"):
            _sql(f"delete from {t} where device_id in (select id from devices where barcode = '{a}')")
        _sql(f"delete from devices where barcode = '{a}'")
