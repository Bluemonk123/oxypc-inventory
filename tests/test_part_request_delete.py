"""Parts Manager → Delete on a request (2026-12-23): gone for good, tag page resets, handed-over stock returns."""
import uuid

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.test_parts_crate_rows import ROOT, _run, _sql


def _seed(bc, name, stage="l1"):
    return _run(f"""
import asyncio, sys, uuid
sys.path.insert(0, r"{ROOT}")
from datetime import timedelta
from sqlalchemy import text
from database import AsyncSessionLocal
from models.device import Device, DeviceStage
from models.part_request import PartRequest, PartSourcingRequest
from models.spare_parts import SparePart
from utils.timezone import app_now
async def main():
    async with AsyncSessionLocal() as db:
        lot = (await db.execute(text("select id from lots limit 1"))).scalar()
        d = Device(id=uuid.uuid4(), barcode="{bc}", lot_id=lot, current_stage=DeviceStage.{stage}, device_type="Laptop", brand="Dell", model="E5400")
        sp = SparePart(id=uuid.uuid4(), part_code="{bc}"[:20], name="{name}", category="Display", make="Dell", model="E5400",
                       qty_in_stock=5, unit_price=100, source="new", crate_number="{bc}")
        db.add_all([d, sp]); await db.flush()
        ids = []
        for i, (st, typ, h) in enumerate((("received", "new", 1), ("handed_over", "new", 2), ("procure", "new", 0), ("requested", "faulty", 0))):
            r = PartRequest(id=uuid.uuid4(), device_id=d.id, barcode="{bc}", stage="l1", part_name="Screen", part_id=sp.id, request_type=typ, status=st,
                            qty_requested=max(h, 1), qty_handed_over=h, requested_by="t", created_at=app_now() - timedelta(hours=9 - i))
            db.add(r); await db.flush(); ids.append(str(r.id))
            if st == "procure":
                db.add(PartSourcingRequest(part_request_id=r.id, part_id=sp.id, part_name="Screen", qty_requested=1, raised_by="t", status="open"))
        await db.commit(); print(sp.id, *ids)
asyncio.run(main())
""").split()


def _clean(bc):
    _sql("delete from app_settings where key = 'parts_stock_mode'")
    _sql(f"delete from part_sourcing_requests where part_id in (select id from spare_parts where crate_number = '{bc}')")
    _sql(f"delete from part_requests where barcode = '{bc}'")
    _sql(f"delete from devices where barcode = '{bc}'")
    _sql(f"delete from spare_parts where crate_number = '{bc}'")


def test_delete_resets_tag_and_stock(app_client, make_user):  # noqa: F811
    bc = "ITDEL" + uuid.uuid4().hex[:7].upper()
    username, password = make_user("admin")
    _login(app_client, username, password)
    csrf = app_client.cookies.get("csrf_token") or "dummy"
    stock = lambda: _sql(f"select qty_in_stock from spare_parts where crate_number = '{bc}'")
    left = lambda: _sql(f"select count(*) from part_requests where barcode = '{bc}'")
    try:
        sp, received, handed, procure, faulty = _seed(bc, "Screen")
        _sql("insert into app_settings (key, value) values ('parts_stock_mode', 'row') on conflict (key) do update set value = 'row'")
        post = lambda rid: app_client.post(f"/part-requests/{rid}/delete", data={"csrf_token": csrf}, follow_redirects=False).headers["location"]

        assert "Requested &times;1" in app_client.get(f"/devices/{bc}").text
        for rid in (faulty, procure):
            assert "success=" in post(rid)
        assert left() == "2" and stock() == "5"                 # nothing handed over, stock untouched
        assert _sql(f"select status, part_request_id is null from part_sourcing_requests where part_id = '{sp}'") == "open|True"
        assert "2+back+in+stock" in post(handed) and stock() == "7"
        page = app_client.get(f"/devices/{bc}").text
        assert "Requested &times;" not in page and "Part Changed</span>" in page      # back to the earlier change

        r = app_client.post("/spare-parts/requests/bulk-action", data={"csrf_token": csrf, "action": "delete", "ids": [received]}).json()
        assert r["processed"] == 1 and left() == "0" and stock() == "8"
        assert "error=" in post(received)                        # already gone
        assert _sql(f"select count(*) from audit_logs where action = 'PART_REQUEST_DELETED' and record_id in ('{received}', '{handed}', '{procure}', '{faulty}')") == "4"
    finally:
        _clean(bc)


def test_fitted_part_on_a_sold_tag_is_kept(app_client, make_user):  # noqa: F811
    bc = "ITDEL" + uuid.uuid4().hex[:7].upper()
    username, password = make_user("admin")
    _login(app_client, username, password)
    csrf = app_client.cookies.get("csrf_token") or "dummy"
    try:
        _sp, received, *_ = _seed(bc, "Screen", "sold")
        loc = app_client.post(f"/part-requests/{received}/delete", data={"csrf_token": csrf}, follow_redirects=False).headers["location"]
        assert "error=Not+deleted" in loc
        assert _sql(f"select count(*) from part_requests where id = '{received}'") == "1"
    finally:
        _clean(bc)
