"""New Sale / Tag Sale find a tag whatever capitals it was saved with
(2026-12-29, Pankaj: 4366030326L0040 "not found")."""
import json
import uuid

from tests.entity_helpers import set_user_entity
from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.test_rental_doc_numbers import _run


def test_sale_ignores_tag_capitals(app_client, make_user):  # noqa: F811
    n = uuid.uuid4().hex[:6].upper()
    a, b, c = f"SC{n}l0001", f"SC{n}l0002", f"SC{n}L0003"      # two saved with a small l
    d_ = f"SC{n}L0004"
    _run(f"""
from models.location import StorageLocation, ZoneType, UnitType
if not (await db.execute(select(StorageLocation.id).where(StorageLocation.unit_id == "SHOWROOM-FLOOR"))).scalar():
    db.add(StorageLocation(zone=ZoneType.showroom, unit_type=UnitType.floor, unit_id="SHOWROOM-FLOOR", description="Showroom", is_active=True))
lot = (await db.execute(text("select id from lots limit 1"))).scalar()
for x in {[a, b, c, d_]!r}:
    db.add(Device(id=uuid.uuid4(), barcode=x, lot_id=lot, current_stage=DeviceStage.l2 if x == {b!r} else DeviceStage.ready_to_sale, entity="SCEnt"))
await db.commit()
""")
    try:
        u, p = make_user("admin")
        set_user_entity(u, "SCEnt")
        _login(app_client, u, p)
        csrf = app_client.cookies.get("csrf_token") or ""
        post = lambda url, **d: app_client.post(url, data={"csrf_token": csrf, **d}, headers={"x-csrf-token": csrf, "x-requested-with": "XMLHttpRequest"}, follow_redirects=False)  # noqa: E731
        typed = [x.upper() for x in (a, b, c)]
        info = post("/sales/new-tag-sale/tag-info", barcodes=",".join(typed + [f"NO{n}"])).json()["tags"]
        assert [(t["barcode"], t["found"]) for t in info] == [(t, True) for t in typed] + [(f"NO{n}", False)]
        assert a in app_client.get(f"/sales/new?barcode={typed[0]}").text      # found, shown as saved
        # Billing From of another entity bills the tags all the same (2026-12-29).
        other = _run(f"""
from models.company import Company
c = Company(company_name="SCO {n}", company_entity="SCOther", is_active=True)
db.add(c)
await db.commit()
print(c.id)
""")
        r = post("/sales/new", barcode=typed[0], sale_price="100", customer_name="X", billing_company_id=other).json()      # New Sale, one tag
        assert r["ok"] and r["sold"] == 1, r
        r = post("/sales/new", sale_page="tag", barcode=",".join(typed[1:]), customer_name="X",   # Tag Sale, own prices
                 price_groups=json.dumps([{"barcodes": typed[1], "price": "200"}, {"barcodes": typed[2], "price": "300"}])).json()
        assert r["ok"] and r["sold"] == 2 and not r["skipped"], r
        got = _run(f"for x in (await db.execute(text(\"select d.barcode, d.current_stage, s.sale_price::int, l.zone, replace(coalesce(s.company_name, ''), ' ', '_'), d.entity from devices d join sales s on s.device_id = d.id left join storage_locations l on l.id = d.location_id where d.barcode like 'SC{n}%' order by 1\"))).all(): print(*x)")
        r = post("/sales/new", barcode=d_, sale_price="50", customer_name="X", sales_person="Internal Only", billing_company_id=other).json()
        assert r["ok"], r
        assert _run(f"print((await db.execute(text(\"select entity from devices where barcode = '{d_}'\"))).scalar())") == "SCEnt"
        # A Sold tag can be sold again (Pankaj): a second sale record.
        r = post("/sales/new", barcode=b, sale_price="250", customer_name="Y").json()
        assert r["ok"] and r["sold"] == 1, r
        assert _run(f"print((await db.execute(text(\"select count(*) from sales s join devices d on d.id = s.device_id where d.barcode = '{b}'\"))).scalar())") == "2"
        assert _run(f"print(*(await db.execute(text(\"select current_stage, location_id from devices where barcode = '{d_}'\"))).one())") == "ready_to_sale None"
        rows = {x.split()[0]: x.split()[1:] for x in got.splitlines()}
        assert rows[a] == ["sold", "100", "showroom", f"SCO_{n}", "SCOther"]     # sold, in the Showroom, now the Billing From entity
        assert rows[b][:3] == ["sold", "200", "showroom"] and rows[c][:3] == ["sold", "300", "showroom"]
    finally:
        _run(f"""
dev = "select id from devices where barcode like 'SC{n}%'"
for t in ("device_costing", "iqc_snapshots", "sales", "stage_movements", "device_location_logs"):
    if (await db.execute(text(f"select to_regclass('{{t}}')"))).scalar():
        await db.execute(text(f"delete from {{t}} where device_id in ({{dev}})"))
await db.execute(text("delete from devices where barcode like 'SC{n}%'"))
await db.execute(text("delete from companies where company_name = 'SCO {n}'"))
await db.commit()
""")
