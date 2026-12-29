"""2026-12-29, Pankaj: a rental / returnable out past its End Date sits in
Payment Due (not Active) with the billing so far; Cancel sends every tag back to
the stage and location it came from; a return with nothing owed is Waive Off."""
import re
import uuid
from datetime import date, timedelta

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.test_rental_doc_numbers import _run


def test_payment_due_tab_cancel_and_zero_return(app_client, make_user):  # noqa: F811
    sfx = uuid.uuid4().hex[:6].upper()
    comp = _run(f"""
from models.company import Company
from models.location import StorageLocation, ZoneType, UnitType, DeviceLocationLog, LocationAction
uid = (await db.execute(text("select id from users limit 1"))).scalar()
lot = (await db.execute(text("select id from lots limit 1"))).scalar()
zone = [z for z in ZoneType if z not in (ZoneType.rental, ZoneType.returnable, ZoneType.showroom, ZoneType.workshop)][0]
loc = StorageLocation(zone=zone, unit_type=UnitType.floor, unit_id="RPD{sfx}", description="t", is_active=True)
db.add(loc)
c = Company(company_name="RPD {sfx}")
db.add(c)
await db.flush()
for x, st in (("A", "ready_to_sale"), ("B", "l2"), ("C", "final_qc"), ("D", "ready_to_sale"), ("E", "ready_to_sale"), ("G", "stock_in"), ("F", "ready_to_sale")):
    st = next(s for s in DeviceStage if s.name == st or s.value == st)
    d = Device(id=uuid.uuid4(), barcode="RPD{sfx}" + x, lot_id=lot, current_stage=st, location_id=loc.id if x == "G" else None)
    db.add(d)
    await db.flush()
    if x == "G":
        db.add(DeviceLocationLog(device_id=d.id, location_id=loc.id, action=LocationAction.moved, actor_id=uid))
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
            assert "error=" not in r.headers["location"], r.headers["location"]
            return r.headers["location"]

        def new(tags, kind, days_ago):
            post("/rentals/new", barcodes=",".join(f"RPD{sfx}{t}" for t in tags), billing_company_id=comp, bill_type="individual",
                 person_name=f"P{sfx}", duration_value="5", duration_unit="days", total_price=str(1500), rental_type=kind,
                 start_date=(date.today() - timedelta(days=days_ago)).isoformat())
            return _run(f"print((await db.execute(text(\"select rental_id from rental_items where barcode = 'RPD{sfx}{tags[0]}'\"))).scalar())")

        def tab(kind, t):
            page = app_client.get(f"/rentals?kind={kind}&tab={t}").text
            n = int(re.search(r'tab=%s[^"]*">[^<]* - (\d+)</a>' % t, page).group(1))
            assert n == page.count('<tr data-idx="')          # the pill count is what the table shows
            return page

        def state(t):
            return _run(f"print(*(await db.execute(text(\"select d.current_stage, s.unit_id from devices d left join storage_locations s on s.id = d.location_id where barcode = 'RPD{sfx}{t}'\"))).one())")

        before = {t: state(t).split()[0] for t in "ABCG"}
        # 5 days from 10 days ago: ended 6 days ago -> Payment Due, 6 x 300 = 1,800.
        late, late_rtb = new("ABCG", "rental", 10), new("D", "returnable", 10)
        fresh, fresh_rtb = new("E", "rental", 0), new("F", "returnable", 0)
        for kind, old, ok in (("rental", late, fresh), ("returnable", late_rtb, fresh_rtb)):
            due, act = tab(kind, "payment_due"), tab(kind, "active")
            assert f"/rentals/{old}\"" in due and f"/rentals/{old}\"" not in act
            assert f"/rentals/{ok}\"" in act and f"/rentals/{ok}\"" not in due
            row = due.split(f"/rentals/{old}\"")[1].split("</tr>")[0]
            assert "1,800" in row and "till today" in row and "Overdue" in row
        assert "Overdue" in app_client.get(f"/rentals/{late}").text
        # Extended -> back in Active, no billing.
        post(f"/rentals/{late_rtb}/extend", new_end_date=(date.today() + timedelta(days=2)).isoformat(), notes="x")
        assert f"/rentals/{late_rtb}\"" in tab("returnable", "active") and f"/rentals/{late_rtb}\"" not in tab("returnable", "payment_due")

        # Cancel: every tag to the stage it came from; Stock In to its own location, repair not to the Showroom.
        assert "tab=cancelled" in post(f"/rentals/{late}/cancel")
        assert {t: state(t).split()[0] for t in "ABCG"} == before
        assert state("G").split()[1] == f"RPD{sfx}"
        assert not _run(f"print(*(await db.execute(text(\"select m.id from stage_movements m join devices d on d.id = m.device_id where d.barcode in ('RPD{sfx}B', 'RPD{sfx}C') and m.to_stage = 'ready_to_sale'\"))).scalars().all())")

        # Returned in time, nothing owed: Waive Off even if Payment Due was sent; Complete.
        loc = post("/rentals/return/submit", barcodes=f"RPD{sfx}F", received_date=date.today().isoformat(), decision="payment_due")
        assert "tab=complete" in loc and "kind=returnable" in loc
        assert _run(f"print(*(await db.execute(text(\"select r.status, x.decision from rental_records r join rental_returns x on x.rental_id = r.id where r.id = '{fresh_rtb}'\"))).one())") == "complete waive_off"
        assert state("F").split()[0] == before["A"]
    finally:
        _run(f"""
dev = "select id from devices where barcode like 'RPD{sfx}%'"
rid = [str(x[0]) for x in (await db.execute(text(f"select distinct rental_id from rental_items where device_id in ({{dev}})"))).all()]
for t in ("rental_return_items", "rental_items", "stage_movements", "device_location_logs"):
    await db.execute(text(f"delete from {{t}} where device_id in ({{dev}})"))
for i in rid:
    await db.execute(text("delete from rental_returns where rental_id = :i"), dict(i=i))
    await db.execute(text("delete from rental_records where id = :i"), dict(i=i))
await db.execute(text("delete from devices where barcode like 'RPD{sfx}%'"))
await db.execute(text("delete from storage_locations where unit_id = 'RPD{sfx}'"))
await db.execute(text("delete from companies where company_name = 'RPD {sfx}'"))
await db.commit()
""")
