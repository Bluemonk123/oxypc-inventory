"""2026-12-23: Move to Sold keeps an existing sale; admin-only permission tabs; Final QC
waiting order; Faulty label; Assistant questions about zone, age, RAM, processor, low stock."""
import uuid

import pytest

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.test_parts_crate_rows import ROOT, _run, _sql


def _device(bc, stage, extra=""):
    _run(f"""
import asyncio, sys, uuid
sys.path.insert(0, r"{ROOT}")
from datetime import timedelta
from sqlalchemy import text
from database import AsyncSessionLocal
from models.device import Device, DeviceStage, StageMovement
from models.part_request import PartRequest
from models.sales import Sale
from utils.timezone import app_now
async def main():
    async with AsyncSessionLocal() as db:
        lot = (await db.execute(text("select id from lots limit 1"))).scalar()
        d = Device(id=uuid.uuid4(), barcode="{bc}", lot_id=lot, current_stage=DeviceStage.{stage}, device_type="Laptop", brand="Dell", model="E5400",
                   entity="OxyPC Computers")
        db.add(d); await db.flush()
        {extra or "pass"}
        await db.commit()
asyncio.run(main())
""")


def _clean(like):
    ids = f"(select id from devices where barcode like '{like}%')"
    _sql(f"delete from iqc_snapshots where device_id in {ids}")
    for t in ("sales", "stage_movements", "part_requests", "work_orders"):
        _sql(f"delete from {t} where device_id in {ids}")
    _sql(f"delete from devices where barcode like '{like}%'")


def _admin(app_client, make_user):  # noqa: F811
    u, p = make_user("admin")
    _login(app_client, u, p)
    return app_client.cookies.get("csrf_token") or "dummy"


def test_move_to_sold_keeps_the_existing_sale(app_client, make_user):  # noqa: F811
    bc = "ITSOLD" + uuid.uuid4().hex[:6].upper()
    csrf = _admin(app_client, make_user)
    sale = 'db.add(Sale(sale_number="{n}", device_id=d.id, sale_price=100, sold_by="t", sold_at=app_now(), sales_person="{sp}"))'
    try:
        _device(bc + "A", "ready_to_sale", sale.format(n=bc + "A", sp="Asha"))
        _device(bc + "B", "ready_to_sale")
        _device(bc + "C", "ready_to_sale", sale.format(n=bc + "C", sp="Internal Only"))
        app_client.post("/iqc/bulk-apply-grade-type", data={"csrf_token": csrf, "barcodes": [bc + x for x in "ABC"], "return_to": "/devices",
                                                            "to_stage": "sold"}, follow_redirects=False)
        q = "select count(*) from sales where device_id = (select id from devices where barcode = '%s')"
        assert [_sql(q % (bc + x)) for x in "ABC"] == ["1", "1", "2"]      # had one, had none, had only an inter-company one
        assert _sql(f"select count(*) from devices where barcode like '{bc}%' and current_stage = 'sold'") == "3"
    finally:
        _clean(bc)


def test_only_an_admin_opens_or_saves_permissions(app_client, make_user):  # noqa: F811
    u, p = make_user("inventory_manager")
    had = _sql("select count(*) from role_module_permissions where role_name = 'inventory_manager' and module = 'admin_master'")
    if had != "0":
        pytest.skip("inventory_manager already has an admin_master row")
    from models.role_permissions import get_cached_perms, set_cached_perms
    before = dict(get_cached_perms("inventory_manager"))
    set_cached_perms("inventory_manager", {**before, "admin_master": {k: True for k in ("enable", "add", "edit", "upload", "delete", "export")}})
    try:
        _login(app_client, u, p)
        csrf = app_client.cookies.get("csrf_token") or "dummy"
        page = app_client.get("/admin/master")
        assert page.status_code == 200 and "Module Permissions" not in page.text and "Dropdown Configuration" in page.text
        for tab in ("permissions", "additional_permissions", "global_visibility", "mfa", "sub_admin"):
            assert app_client.get(f"/admin/master?main_tab={tab}", follow_redirects=False).status_code == 302, tab
        for url in ("permissions/save", "permissions/save-additional", "permissions/save-sub-admin", "permissions/add-role",
                    "mfa/roles", "global-visibility/toggle", "email/settings"):
            r = app_client.post(f"/admin/master/{url}", data={"csrf_token": csrf, "role_name": "zz", "display_name": "zz", "role": "admin"},
                                follow_redirects=False)
            assert r.status_code == 403, (url, r.status_code)
    finally:
        set_cached_perms("inventory_manager", before)


def test_final_qc_lists_the_longest_wait_first(app_client, make_user):  # noqa: F811
    bc = "ITWAIT" + uuid.uuid4().hex[:6].upper()
    _admin(app_client, make_user)
    mv = 'db.add(StageMovement(device_id=d.id, to_stage=DeviceStage.final_qc, moved_by="t", moved_at=app_now() - timedelta(days={n})))'
    try:
        _device(bc + "NEW", "final_qc", mv.format(n=1))
        _device(bc + "OLD", "final_qc", mv.format(n=9))
        html = app_client.get("/cosmetic/final_qc").text
        assert html.index(f'data-barcode="{bc}OLD"') < html.index(f'data-barcode="{bc}NEW"')
        assert "9 days" in html and "1 day<" in html and "Waiting since" in html
    finally:
        _clean(bc)


def test_faulty_request_is_named_on_the_tag_page(app_client, make_user):  # noqa: F811
    bc = "ITFLT" + uuid.uuid4().hex[:6].upper()
    _admin(app_client, make_user)
    try:
        _device(bc, "l1", 'db.add(PartRequest(id=uuid.uuid4(), device_id=d.id, barcode="' + bc + '", stage="l1", part_name="Screen", request_type="faulty", '
                          'status="requested", qty_requested=1, qty_handed_over=0, requested_by="t"))')
        assert "Faulty &ndash; Requested &times;1" in app_client.get(f"/devices/{bc}").text
    finally:
        _clean(bc)


@pytest.mark.parametrize("q,cat,spec", [
    ("spare parts low stock", "part", {"lowstock": "1"}),
    ("parts out of stock", "part", {"lowstock": "0"}),
    ("tags older than 2 weeks", "tag", {"agedays": "14"}),
    ("tags in final qc more than 5 days", "tag", {"stagedays": "5"}),
    ("tags waiting more than 7 days", "tag", {"stagedays": "7"}),
    ("oldest tags", "tag", {"oldest": "1"}),
    ("tags in trc floor", "tag", {"zone": "workshop"}),
    ("16gb ram laptops", "tag", {"ram": "16"}),
    ("laptops with 8gb ram and 512gb ssd", "tag", {"ram": "8", "sto": "512"}),
    ("11th gen laptops", "tag", {"gen": "11"}),
    ("tags in ready for sale", "tag", None),
    ("sales on 10th dec", "sale", None),
    ("dell laptops in stock", "tag", None),
])
def test_assistant_reads_the_new_questions(q, cat, spec):
    from services import assistant as A

    class U:
        role = "admin"
        username = "x"
    p = A.parse(q, U())
    assert p["cats"][:1] == [cat] and p.get("spec") == spec
