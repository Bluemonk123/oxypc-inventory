"""Rental -> Returnable (2026-12-01, Pankaj): rentals made before Returnables
existed can be converted by an admin — new RTB-<year>-NNNN number, moved to
the Returnables tab, tags still out go to Location RETURNABLE. New
Returnables are numbered RTB- too; Rentals stay RNT-."""
import pathlib
import subprocess
import sys
import uuid

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)


def _run(src):
    r = subprocess.run([sys.executable, "-c", src], capture_output=True, text=True, cwd=ROOT, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    return r.stdout.strip()


def test_convert_rental_to_returnable(app_client, make_user, monkeypatch):  # noqa: F811
    sfx = uuid.uuid4().hex[:6].upper()
    bc = f"ITCV{sfx}"
    rid = _run(f"""
import asyncio, sys, uuid
from datetime import date, timedelta
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import select
from database import AsyncSessionLocal
from models.lot import Lot
from models.device import Device, DeviceStage
from models.rental import RentalRecord, RentalItem
async def main():
    async with AsyncSessionLocal() as db:
        lot = (await db.execute(select(Lot).limit(1))).scalars().first()
        d = Device(id=uuid.uuid4(), barcode="{bc}", lot_id=lot.id, current_stage=DeviceStage.on_rent)
        db.add(d); await db.flush()
        r = RentalRecord(rental_number="RNT-IT{sfx}", status="active", bill_type="individual", person_name="IT Conv",
                         duration_value=1, duration_unit="months", start_date=date.today() - timedelta(days=5),
                         end_date=date.today() + timedelta(days=25), total_quantity=1, total_price=1000)
        db.add(r); await db.flush()
        db.add(RentalItem(rental_id=r.id, device_id=d.id, barcode="{bc}"))
        await db.commit()
        print(r.id)
asyncio.run(main())
""")
    try:
        import routers.rentals as rr
        assert rr.CONVERTIBLE_TO_RETURNABLE == {"RNT-2026-0002", "RNT-2026-0003", "RNT-2026-0004"}
        # Any other rental: no button, refused — one-time fix for those three only.
        u0, p0 = make_user("admin")
        _login(app_client, u0, p0)
        assert "Convert to Returnable" not in app_client.get(f"/rentals/{rid}").text
        csrf = app_client.cookies.get("csrf_token") or "dummy"
        r = app_client.post(f"/rentals/{rid}/convert-to-returnable", data={"csrf_token": csrf},
                            headers={"X-CSRF-Token": csrf}, follow_redirects=False)
        assert "error=" in r.headers.get("location", "")
        monkeypatch.setattr(rr, "CONVERTIBLE_TO_RETURNABLE", rr.CONVERTIBLE_TO_RETURNABLE | {"RNT-IT{sfx}".format(sfx=sfx)})
        app_client.cookies.clear()
        # Non-admin with Rentals edit: no button, refused.
        s, sp = make_user("sales")
        _login(app_client, s, sp)
        csrf = app_client.cookies.get("csrf_token") or "dummy"
        r = app_client.post(f"/rentals/{rid}/convert-to-returnable", data={"csrf_token": csrf},
                            headers={"X-CSRF-Token": csrf}, follow_redirects=False)
        assert r.status_code in (403, 302, 303) and "is+now+Returnable" not in r.headers.get("location", "").replace("%20", "+")
        app_client.cookies.clear()
        u, pw = make_user("admin")
        _login(app_client, u, pw)
        assert "Convert to Returnable" in app_client.get(f"/rentals/{rid}").text
        csrf = app_client.cookies.get("csrf_token") or "dummy"
        r = app_client.post(f"/rentals/{rid}/convert-to-returnable", data={"csrf_token": csrf},
                            headers={"X-CSRF-Token": csrf}, follow_redirects=False)
        assert r.status_code == 302 and "success=" in r.headers["location"], r.headers.get("location")
        out = _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
import models  # noqa
from sqlalchemy import select
from database import AsyncSessionLocal
from models.rental import RentalRecord
from models.device import Device
from models.location import StorageLocation
async def main():
    async with AsyncSessionLocal() as db:
        r = await db.get(RentalRecord, __import__("uuid").UUID("{rid}"))
        d = (await db.execute(select(Device).where(Device.barcode == "{bc}"))).scalar_one()
        loc = await db.get(StorageLocation, d.location_id) if d.location_id else None
        print(r.rental_number, r.rental_type, r.duration_value, r.duration_unit, loc.unit_id if loc else None)
asyncio.run(main())
""").split()
        assert out[0].startswith("RTB-") and out[1] == "returnable" and out[2:4] == ["1", "months"] and out[4] == "RETURNABLE", out
        assert "Convert to Returnable" not in app_client.get(f"/rentals/{rid}").text
    finally:
        _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        p = {{"b": "{bc}", "r": "{rid}"}}
        await db.execute(text("delete from rental_items where rental_id = cast(:r as uuid)"), p)
        await db.execute(text("delete from rental_records where id = cast(:r as uuid)"), p)
        for t in ("device_location_logs", "stage_movements", "iqc_snapshots"):
            await db.execute(text(f"delete from {{t}} where device_id in (select id from devices where barcode = :b)"), p)
        await db.execute(text("delete from devices where barcode = :b"), p)
        await db.commit()
asyncio.run(main())
""")


def test_summary_pdf_has_annexure_and_invoice_design():
    import pathlib
    t = (pathlib.Path(ROOT) / "templates/rentals/print.html").read_text(encoding="utf-8")
    # Document name sits beside the barcode since 2026-12-02 (the black "band" box was removed)
    # Terms come from the document's policy page since the 2026-12-10 documents redesign.
    assert "Added Item Tags - Annexure A" in t and 'doc_head(ent, brand, r.rental_number, doc_title)' in t
    assert "policy_page(" in t
