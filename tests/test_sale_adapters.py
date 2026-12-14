"""Adapters on New Sale / Tag Sale (2026-12-01, Pankaj).

- Unit Price x Qty = Total, or Total / Qty = Unit Price, worked out on the
  server (never trusted from the browser);
- saved once per sale, on its first tag;
- the invoice adds an "Adapter" line last, and Device + Adapter (both
  GST-inclusive) = Grand Total, with Taxable + GST worked out of it."""
import asyncio
import pathlib
import re
import sys
import uuid
from decimal import Decimal

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.test_sale_company_resolution import _run, _cleanup_device_and_sale, _seed_company, _cleanup_company

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)


def test_adapter_values():
    from routers.sales import _adapter_values as av
    run = lambda *a: asyncio.run(av(*a))   # noqa: E731
    assert run("no", "3", "100", "") == (0, None, None)
    assert run("yes", "3", "100", "") == (3, Decimal("100.00"), Decimal("300.00"))
    assert run("yes", "4", "", "1000") == (4, Decimal("250.00"), Decimal("1000.00"))
    assert run("yes", "2", "99.5", "5000") == (2, Decimal("99.50"), Decimal("199.00"))   # unit wins
    assert isinstance(run("yes", "0", "100", "")[0], str)
    assert isinstance(run("yes", "2", "", "")[0], str)
    assert isinstance(run("yes", "2", "-5", "")[0], str)


def _seed(barcodes, entity):
    _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import select
from database import AsyncSessionLocal
from models.lot import Lot
from models.device import Device, DeviceStage
async def main():
    async with AsyncSessionLocal() as db:
        lot = (await db.execute(select(Lot).limit(1))).scalars().first()
        for bc in {barcodes!r}:
            db.add(Device(barcode=bc, lot_id=lot.id, brand="ITestBrand", model="ITestModel",
                          current_stage=DeviceStage.ready_to_sale, device_price=1000, entity="{entity}"))
        await db.commit()
asyncio.run(main())
""")


def _sales(barcodes):
    out = _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
import models  # noqa
from sqlalchemy import select
from database import AsyncSessionLocal
from models.device import Device
from models.sales import Sale
async def main():
    async with AsyncSessionLocal() as db:
        for bc in {barcodes!r}:
            s = (await db.execute(select(Sale).join(Device, Device.id == Sale.device_id)
                                  .where(Device.barcode == bc))).scalar_one()
            print(bc, s.id, s.adapter_qty or 0, s.adapter_unit_price, s.adapter_total)
asyncio.run(main())
""")
    return {ln.split()[0]: ln.split()[1:] for ln in out.splitlines() if ln.strip()}


def test_sale_with_adapters_and_invoice(app_client, make_user):  # noqa: F811
    sfx = uuid.uuid4().hex[:6].upper()
    tags = [f"ITADP{sfx}A", f"ITADP{sfx}B"]
    entity = f"ITestAdpEnt{sfx}"
    company = _seed_company(f"ITest Adapter Co {sfx}", entity)
    _seed(tags, entity)
    try:
        u, p = make_user("admin")
        _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        await db.execute(text("update users set entity = :e where username = :u"), {{"e": "{entity}", "u": "{u}"}})
        await db.commit()
asyncio.run(main())
""")
        _login(app_client, u, p)
        csrf = app_client.cookies.get("csrf_token") or "dummy"
        r = app_client.post("/sales/new", data={
            "csrf_token": csrf, "barcode": ",".join(tags), "sale_price": "11800", "customer_state": "Delhi", "invoice_no": f"ITINV-{sfx}",
            "adapter_included": "yes", "adapter_qty": "2", "adapter_unit_price": "", "adapter_total": "1180",
        }, follow_redirects=False)
        assert r.status_code in (302, 200), r.text[:400]
        assert "error" not in (r.headers.get("location") or "")
        s = _sales(tags)
        with_adp = [bc for bc, v in s.items() if v[1] != "0"]
        assert len(with_adp) == 1, s                                  # once per sale
        sid, qty, unit, total = s[with_adp[0]]
        assert (qty, unit, total) == ("2", "590.00", "1180.00")
        html = app_client.get(f"/invoices/print/{sid}").text
        assert "<b>Adapter</b>" in html and "8504" in html
        grand = re.search(r'class="grand-row">.*?&#8377; ([\d,\.]+)</td>', html, re.S).group(1)
        assert grand.replace(",", "") == "24780.00"                   # both tags + adapters, GST-inclusive
        # One Invoice Number = one invoice (2026-12-01): every tag is a line on
        # either tag's invoice, the adapters once, the total covers all.
        assert all(t in html for t in tags)
        other = s[[bc for bc in tags if bc not in with_adp][0]][0]
        html2 = app_client.get(f"/invoices/print/{other}").text
        assert all(t in html2 for t in tags) and html2.count("<b>Adapter</b>") == 1
        grand2 = re.search(r'class="grand-row">.*?&#8377; ([\d,\.]+)</td>', html2, re.S).group(1)
        assert grand2.replace(",", "") == "24780.00"                  # 2 x 11800 + 1180
        dc = app_client.get(f"/invoices/waybill/{other}").text
        assert all(t in dc for t in tags) and "<b>Adapter</b>" in dc and "DELIVERY CHALLAN" in dc
        assert re.search(r"Total Quantity</td><td[^>]*>4<", dc)        # 2 tags + 2 adapters
        # Asked for adapters but no price: refused, nothing sold.
        _seed([f"ITADP{sfx}C"], entity)
        r = app_client.post("/sales/new", data={
            "csrf_token": csrf, "barcode": f"ITADP{sfx}C", "sale_price": "5000",
            "adapter_included": "yes", "adapter_qty": "1"}, follow_redirects=False)
        assert "Enter the Adapter Unit Price or Adapter Total Price" in r.text
    finally:
        _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        ids = "select id from devices where barcode like :t"
        sids = f"select id from sales where device_id in ({{ids}})"
        await db.execute(text(f"delete from iqc_snapshots where sale_id in ({{sids}})"), {{"t": "ITADP{sfx}%"}})
        await db.execute(text(f"delete from iqc_snapshots where device_id in ({{ids}})"), {{"t": "ITADP{sfx}%"}})
        await db.commit()
asyncio.run(main())
""")
        for bc in tags + [f"ITADP{sfx}C"]:
            _cleanup_device_and_sale(bc)
        _cleanup_company(company)
