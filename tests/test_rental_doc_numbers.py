"""Rentals carry Finance's Invoice Number, Returnables a DC number (2026-12-29,
Pankaj): typed on the New form or added / corrected on the detail page, shown on
the detail page, the list and both PDFs."""
import pathlib
import subprocess
import sys
import uuid

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)


def _run(body):
    src = (f"import asyncio, sys, uuid\nsys.path.insert(0, r'{ROOT}')\nfrom sqlalchemy import select, text\n"
           "from database import AsyncSessionLocal\nfrom models.device import Device, DeviceStage\n"
           "async def main():\n    async with AsyncSessionLocal() as db:\n"
           + "\n".join("        " + l for l in body.strip().splitlines()) + "\nasyncio.run(main())\n")
    r = subprocess.run([sys.executable, "-c", src], capture_output=True, text=True, cwd=ROOT, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    return r.stdout.strip()


def test_invoice_and_dc_numbers(app_client, make_user):  # noqa: F811
    sfx = uuid.uuid4().hex[:6].upper()
    comp = _run(f"""
lot = (await db.execute(text("select id from lots limit 1"))).scalar()
for x in "AB":
    db.add(Device(id=uuid.uuid4(), barcode="RDN{sfx}" + x, lot_id=lot, current_stage=DeviceStage.ready_to_sale))
from models.company import Company
c = Company(company_name="RDN {sfx}")
db.add(c)
await db.commit()
print(c.id)
""")
    try:
        u, p = make_user("admin")
        _login(app_client, u, p)
        csrf = app_client.cookies.get("csrf_token") or ""

        def post(url, **d):
            r = app_client.post(url, data={"csrf_token": csrf, **d}, headers={"x-csrf-token": csrf}, follow_redirects=False)
            assert r.status_code in (302, 303), (url, r.status_code, r.text[:200])
            return r.headers["location"]

        for tag, kind, field, other, label in (("A", "rental", "invoice_number", "delivery_challan", "Invoice No."),
                                               ("B", "returnable", "delivery_challan", "invoice_number", "DC No.")):
            loc = post("/rentals/new", barcodes=f"RDN{sfx}{tag}", billing_company_id=comp, bill_type="individual", person_name=f"P{sfx}",
                       duration_value="5", duration_unit="days", total_price="100", rental_type=kind,
                       **{field: f"N1-{sfx}{tag}", other: "WRONG"})
            assert "success=" in loc, loc
            rid, got, wrong = _run(f"r = (await db.execute(text(\"select r.id, r.{field}, r.{other} from rental_records r join rental_items i on i.rental_id = r.id where i.barcode = 'RDN{sfx}{tag}'\"))).one()\nprint(r[0], r[1], r[2])").split()
            assert (got, wrong) == (f"N1-{sfx}{tag}", "None")
            assert "saved" in post(f"/rentals/{rid}/doc-number", number=f"  N2-{sfx}{tag} ")
            # List search box: row is found by tag, system number and typed number.
            cell = app_client.get(f"/rentals?kind={kind}").text.split(f"/rentals/{rid}\"")[0].rsplit('data-search="', 1)[1]
            assert f"RDN{sfx}{tag}" in cell and f"N2-{sfx}{tag}" in cell and ("RTB-" if kind == "returnable" else "RNT-") in cell
            for url in (f"/rentals/{rid}", f"/rentals?kind={kind}", f"/rentals/{rid}/print", f"/rentals/{rid}/challan"):
                page = app_client.get(url).text
                assert f"N2-{sfx}{tag}" in page and label in page, url
                assert f"N1-{sfx}{tag}" not in page, url
            post(f"/rentals/{rid}/doc-number", number="")
            assert label not in app_client.get(f"/rentals/{rid}/challan").text     # empty: no line in the PDF
            post(f"/rentals/{rid}/cancel")
            assert "error=" in post(f"/rentals/{rid}/doc-number", number="X")
    finally:
        _run(f"""
dev = "select id from devices where barcode like 'RDN{sfx}%'"
rid = [x[0] for x in (await db.execute(text(f"select distinct rental_id from rental_items where device_id in ({{dev}})"))).all()]
for t in ("rental_items", "stage_movements", "device_location_logs"):
    await db.execute(text(f"delete from {{t}} where device_id in ({{dev}})"))
for i in rid:
    await db.execute(text("delete from rental_records where id = :i"), dict(i=i))
await db.execute(text("delete from devices where barcode like 'RDN{sfx}%'"))
await db.execute(text("delete from companies where company_name = 'RDN {sfx}'"))
await db.commit()
""")
