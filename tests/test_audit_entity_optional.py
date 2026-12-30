"""Perform Audit: Audit/Physical Entity is optional (2026-12-30, Pankaj). Left
empty, each tag counts under its own entity, by scan and by upload."""
import uuid

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.test_rental_doc_numbers import _run

DAY = "2019-03-04"


def test_empty_entity_uses_the_tags_own(app_client, make_user):  # noqa: F811
    n = uuid.uuid4().hex[:6].upper()
    a, b, c, d = (f"AE{n}{x}" for x in "ABCD")
    loc = _run(f"""
from models.location import StorageLocation, ZoneType, UnitType
lot = (await db.execute(text("select id from lots limit 1"))).scalar()
for x, e in {[(a, "OxyPC Computers"), (b, "Renew Circuits"), (c, "Renew Circuits"), (d, "Deshwal")]!r}:
    db.add(Device(id=uuid.uuid4(), barcode=x, lot_id=lot, current_stage=DeviceStage.ready_to_sale, entity=e))
z = [z for z in ZoneType if z not in (ZoneType.rental, ZoneType.returnable, ZoneType.showroom)][0]
l = StorageLocation(zone=z, unit_type=UnitType.floor, unit_id="AE{n}", description="t", is_active=True)
db.add(l)
await db.commit()
print(l.id)
""")
    try:
        u, p = make_user("admin")
        _login(app_client, u, p)
        csrf = app_client.cookies.get("csrf_token") or "dummy"
        h = {"X-CSRF-Token": csrf}
        base = {"csrf_token": csrf, "report_date": DAY, "my_stage": "ready_to_sale", "my_location_id": loc}
        assert "Tag's own entity" in app_client.get("/audits").text
        assert app_client.post("/audits/submit", data={**base, "barcode": a}, headers=h).json()["ok"]
        r = app_client.post("/audits/upload", data=base, headers=h,
                            files={"file": ("t.txt", f"{b}\n{d}\nAE{n}ZZ\n".encode(), "text/plain")}).json()
        assert r["ok"], r
        # An entity picked by hand still wins; one that isn't audited is refused.
        assert app_client.post("/audits/submit", data={**base, "barcode": c, "my_entity": "OxyPC Computers"}, headers=h).json()["ok"]
        assert not app_client.post("/audits/submit", data={**base, "barcode": c, "my_entity": "Deshwal"}, headers=h).json()["ok"]
        got = _run(f"for x in (await db.execute(text(\"select barcode, my_entity from audit_record_items where barcode like 'AE{n}%'\"))).all(): print(x[0], x[1], sep='|')")
        assert set(got.splitlines()) == {f"{a}|OxyPC Computers", f"{b}|Renew Circuits", f"{c}|OxyPC Computers", f"{d}|None", f"AE{n}ZZ|None"}
        # A tag not in the system still shows as Missing, on the page and in the export.
        assert app_client.get("/audits/matrix", params={"report_date": DAY}).json()["missing"].get("No entity") == 1
        import io
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(app_client.get("/audits/matrix/export", params={"report_date": DAY}).content))
        assert [r[3] for r in wb["Missing Tags"].iter_rows(min_row=2, values_only=True)] == [f"AE{n}ZZ"]
        _run(f"""
from datetime import date
from routers.physical_audits import _floor_data
cells = (await _floor_data(db, date.fromisoformat("{DAY}")))["cells"]
got = {{e: sorted(i.barcode for i in c["scanned"] if i.barcode.startswith("AE{n}")) for (e, f), c in cells.items() if f == "trc" and e != "No entity"}}
assert got == {{"OxyPC Computers": ["{a}", "{c}"], "Renew Circuits": ["{b}"]}}, got
""")
    finally:
        _run(f"""
rec = [r for (r,) in (await db.execute(text("select distinct audit_record_id from audit_record_items where barcode like 'AE{n}%'"))).all()]
await db.execute(text("delete from audit_record_items where barcode like 'AE{n}%'"))
for r in rec:
    await db.execute(text("delete from audit_records where id = :r"), dict(r=r))
await db.execute(text("delete from devices where barcode like 'AE{n}%'"))
await db.execute(text("delete from storage_locations where unit_id = 'AE{n}'"))
await db.commit()
""")


def test_difference_waits_for_the_first_scan():
    import pathlib
    src = (pathlib.Path(__file__).resolve().parent.parent / "templates/audits/list.html").read_text(encoding="utf-8")
    assert "status === 'Not Start Yet' && col === 'difference'" in src and src.count("fmWait(") >= 4
    assert 'card-body p-0 card-body-flush' in src
