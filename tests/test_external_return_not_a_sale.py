"""An External Tag return keeps the customer's details on a Rs 0 sale record
(2026-12-31, Pankaj): the tag was never sold here and sits in RMA Devices, so
the record stays out of the Sales List, its exports, Gate Pass and the counts.
Sending the repaired tag back makes a real sale, which shows."""
import uuid

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.test_rental_doc_numbers import _run


def test_external_return_record_is_not_listed_as_a_sale(app_client, make_user):  # noqa: F811
    tag = "XRT" + uuid.uuid4().hex[:7].upper()
    try:
        u, p = make_user("admin")
        _login(app_client, u, p)
        csrf = app_client.cookies.get("csrf_token") or ""
        r = app_client.post("/returns/new/external", data={
            "csrf_token": csrf, "tag_number": tag, "customer_name": "Cust " + tag, "customer_phone": "9999999999",
            "entity": "OxyPC", "make": "Dell", "model": "E3400", "serial_number": "S" + tag, "cpu": "i5", "generation": "8th",
            "ram": "8", "storage": "256", "reason": "Not working", "condition_on_return": "Fair", "complaint_text": "Dead", "quantity": "1",
            "paid_repair": "0", "charge_decision": "waive_off", "waiver_reason": "test", "customer_address": "Delhi"},
            headers={"x-csrf-token": csrf}, follow_redirects=False)
        assert r.status_code == 302 and "success=" in r.headers["location"], (r.status_code, r.text[:300])
        stage, n = _run(f"""
d = (await db.execute(select(Device).where(Device.barcode == "{tag}"))).scalar_one()
print(d.current_stage.value, (await db.execute(text("select count(*) from sales where device_id = :i"), {{"i": d.id}})).scalar())
""").split()
        assert (stage, n) == ("rma", "1")                                   # record kept, tag in RMA Devices

        def hidden(yes):
            data = app_client.get("/sales/data", params={"q": tag}).json()
            assert (data["recordsTotal"] == 0) is yes, data
            assert (tag in app_client.get("/sales/export", params={"q": tag}).text) is not yes
            assert (tag in app_client.get("/reports/export/sales").text) is not yes
            assert (not app_client.get("/sales/ids", params={"q": tag}).json()["ids"]) is yes
            assert (tag in app_client.get("/gate-pass/data", params={"search[value]": tag, "search": tag}).text) is not yes
        hidden(True)
        for url in ("/sales", "/sales?grade=A", "/sales?sale_type=normal", "/dashboard", "/sales-coordinator", "/returns",
                    "/stock", "/reports/sales", "/telesales-dashboard"):
            assert app_client.get(url).status_code == 200, url
        assert tag in app_client.get("/repair/rma").text                      # still in RMA Devices
        # what Ready to Dispatch adds for the same tag: a real sale, listed
        _run(f"""
await db.execute(text("insert into sales (id, sale_number, device_id, sale_price, sold_by, sold_at, warranty_type, notes) "
                      "select gen_random_uuid(), 'T-{tag}', id, 0, 'x', now(), 'none', 'Re-sale after customer return (Return x)' from devices where barcode = '{tag}'"))
await db.commit()
""")
        hidden(False)
        assert app_client.get("/sales/data", params={"q": tag}).json()["recordsTotal"] == 1
    finally:
        _run(f"""
i = (await db.execute(text("select id from devices where barcode = '{tag}'"))).scalar()
if i:
    for t in ("iqc_snapshots", "returns", "sales", "stage_movements", "work_orders", "iqc_inspections", "device_location_logs"):
        await db.execute(text("delete from " + t + " where device_id = :i"), {{"i": i}})
    await db.execute(text("delete from devices where id = :i"), {{"i": i}})
    await db.commit()
""")


def test_sale_types_stay(app_client, make_user):  # noqa: F811
    """Normal, Replaced, Credit Note and Repaired sales are listed, each under its own Sale
    Type; only the return records are left out."""
    sfx = "STY" + uuid.uuid4().hex[:6].upper()
    rows = {  # tag: (price, payment mode, note, Device.replaced)
        "NORM": (5000, "cash", None, None),
        "REPL": (0, None, "Replacement for returned tag X", "Replaced with X"),
        "CNEW": (0, "Credit Note", "Credit Note — Payment Invoice Done; tag replaced by CNX", None),
        "COLD": (0, "Credit Note", "Placeholder sale — Credit Note tag", None),      # old record, finished
        "CWIP": (0, None, "Placeholder sale — Credit Note tag", None),               # old record, not finished
        "XTAG": (0, None, "Placeholder sale — External Tag return, no prior sale in system", None),
        "RPRD": (900, "cash", "Re-sale after customer return (Return x)", None),     # same laptop handed back
        "RRPL": (0, "cash", "Re-sale after customer return (Return x) — replacement for Y", "Replaced with Y"),
        "NREC": (0, None, "Placeholder sale — device was marked Sold with no sale record on file", None)}
    try:
        _run(f"""
from models.sales import Sale
from utils.timezone import app_now
lot = (await db.execute(text("select id from lots limit 1"))).scalar()
for k, (price, mode, note, rep) in {rows!r}.items():
    d = Device(id=uuid.uuid4(), barcode="{sfx}" + k, lot_id=lot, current_stage=DeviceStage.sold, entity="OxyPC", replaced=rep)
    db.add(d)
    await db.flush()
    db.add(Sale(sale_number="{sfx}" + k, device_id=d.id, sale_price=price, payment_mode=mode, notes=note, sold_by="x",
                sold_at=app_now(), warranty_type="none"))
await db.commit()
""")
        u, p = make_user("admin")
        _login(app_client, u, p)

        def listed(**kw):
            txt = app_client.get("/sales/export", params={"q": sfx, **kw}).text
            assert app_client.get("/sales/data", params={"q": sfx, **kw}).json()["recordsTotal"] == txt.count(sfx) // 2
            return {k for k in rows if sfx + k in txt}
        assert listed() == {"NORM", "REPL", "CNEW", "COLD", "NREC", "RPRD", "RRPL"}
        assert listed(sale_type="normal") == {"NORM", "NREC"}
        assert listed(sale_type="replaced") == {"REPL", "RRPL"}
        assert listed(sale_type="repaired") == {"RPRD"}
        assert listed(sale_type="credit_note") == {"CNEW", "COLD"}

        def row(k):
            return str(app_client.get("/sales/data", params={"q": sfx + k}).json()["data"][0])
        assert ">Repaired<" in row("RPRD") and ">Repaired<" not in row("RRPL") + row("NORM")
        # Back for Repair: the original sale, only while the tag is with us for repair
        assert "Back for Repair" not in row("NORM")
        _run(f"""
from models.sales import Return, Sale
d = (await db.execute(select(Device).where(Device.barcode == "{sfx}NORM"))).scalar_one()
s = (await db.execute(select(Sale).where(Sale.device_id == d.id))).scalar_one()
db.add(Return(sale_id=s.id, device_id=d.id, processed_by="x", approval_status="approved"))
d.return_status, d.tag_return_status, d.current_stage = True, "Return for Repair", DeviceStage.rma
await db.commit()
""")
        assert listed(sale_type="back_repair") == {"NORM"} and listed(sale_type="normal") == {"NREC"}
        assert len(listed(sale_type="normal,replaced,credit_note,repaired,back_repair")) == 7
        cells = app_client.get("/sales/data", params={"q": sfx + "NORM"}).json()["data"][0]
        assert "Back for Repair" in cells[2]                                 # under the Invoice number
        assert "Back for Repair" in row("NORM") and "Back for Repair" not in row("RPRD")
        _run(f"""
await db.execute(text("update devices set current_stage = 'sold', return_status = false where barcode = '{sfx}NORM'"))
await db.commit()
""")
        assert "Back for Repair" not in row("NORM")
    finally:
        _run(f"""
for t in ("iqc_snapshots", "returns", "sales"):
    await db.execute(text("delete from " + t + " where device_id in (select id from devices where barcode like '{sfx}%')"))
await db.execute(text("delete from devices where barcode like '{sfx}%'"))
await db.commit()
""")


def test_repaired_laptop_is_not_counted_twice(app_client, make_user):  # noqa: F811
    """Sold for 22,000, came back, repaired, handed back: 22,000 in total, one sale.
    The old hand-back rows (full price again) are listed on Data Fixes and set to 0."""
    tag = "RDB" + uuid.uuid4().hex[:7].upper()
    def figures():
        return [float(x) for x in _run(f"""
from models.sales import Sale
import routers.reports as R
from types import SimpleNamespace
R.templates = SimpleNamespace(TemplateResponse=lambda name, ctx: ctx)      # the page's own rows
from services.business_pl import compute_year_revenue, compute_year_device_cogs
from utils.sales_person import counted_sale
from sqlalchemy import func
from utils.timezone import app_now
y = app_now().year
ln = "{tag}"
lots = [r for r in (await R.lot_pl_report(None, db, None))["lot_pl"] if r["lot_number"] == ln]
print(sum(await compute_year_revenue(db, y)), sum(await compute_year_device_cogs(db, y)),
      (await db.execute(select(func.count(Sale.id)).join(Device).where(Device.barcode == ln, counted_sale()))).scalar(),
      lots[0]["revenue"])
""").split()]
    try:
        _run(f"""
from datetime import timedelta
from models.lot import Lot
from models.sales import Sale, Return
from utils.timezone import app_now
lot = Lot(lot_number="{tag}", supplier_name="T", buying_price=1000, qty=1, purchase_date=app_now())
db.add(lot)
await db.flush()
d = Device(id=uuid.uuid4(), barcode="{tag}", lot_id=lot.id, current_stage=DeviceStage.sold, entity="OxyPC", device_price=1000)
db.add(d)
await db.flush()
db.add(Sale(sale_number="A{tag}", device_id=d.id, sale_price=22000, payment_mode="cash", sold_by="x", sold_at=app_now() - timedelta(minutes=9), warranty_type="none"))
await db.commit()
""")
        once = figures()
        assert once[2:] == [1, 22000]
        _run(f"""
from models.sales import Sale, Return
from routers.stock import resell_after_return
from types import SimpleNamespace
d = (await db.execute(select(Device).where(Device.barcode == "{tag}"))).scalar_one()
s = (await db.execute(select(Sale).where(Sale.device_id == d.id))).scalar_one()
r = Return(sale_id=s.id, device_id=d.id, processed_by="x", approval_status="approved")
db.add(r)
await db.flush()
await resell_after_return(db, d, r, SimpleNamespace(username="x"))
await db.commit()
""")
        assert figures() == once                                             # new hand-back: 0, not counted again
        _run(f"await db.execute(text(\"update sales set sale_price = 22000 where notes like 'Re-sale after%' and device_id = (select id from devices where barcode = '{tag}')\"))\nawait db.commit()")
        assert figures() == [once[0] + 22000, once[1] + 1000, 2, 22000]      # how it was before the fix
        u, p = make_user("admin")
        _login(app_client, u, p)
        page = app_client.get("/admin/system/data-fixes").text.split('data-df="repaired-sales-zero"', 1)[1].split("data-df=", 1)[0]
        assert tag in page and "22,000" in page and "counted twice" in page
        csrf = app_client.cookies.get("csrf_token") or ""
        r = app_client.post("/admin/system/repaired-sales-zero", data={"csrf_token": csrf}, headers={"x-csrf-token": csrf})
        assert r.json()["ok"] and r.json()["changed"] >= 1
        after = figures()                                                    # other tests' old rows are set to 0 as well
        assert after[0] == once[0] + 22000 - r.json()["amount"] and after[2:] == [1, 22000]
        cell = app_client.get("/sales/data", params={"q": tag}).json()
        assert cell["recordsTotal"] == 2 and cell["revenueFiltered"] == 22000 and ">Repaired<" in str(cell["data"])
        assert app_client.post("/admin/system/repaired-sales-zero", data={"csrf_token": csrf}, headers={"x-csrf-token": csrf}).json()["changed"] == 0
        assert _run(f"print((await db.execute(text(\"select count(*) from audit_logs where action = 'REPAIRED_SALES_ZEROED' and old_value::text like '%A{tag}%' \"))).scalar())") == "0"   # the first sale was not touched
    finally:
        _run(f"""
i = (await db.execute(text("select id from devices where barcode = '{tag}'"))).scalar()
for t in ("iqc_snapshots", "returns", "sales", "stage_movements", "work_orders", "device_location_logs"):
    await db.execute(text("delete from " + t + " where device_id = :i"), {{"i": i}})
await db.execute(text("delete from devices where id = :i"), {{"i": i}})
await db.execute(text("delete from lots where lot_number = '{tag}'"))
await db.commit()
""")
