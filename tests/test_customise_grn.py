"""Customise modal GRN (2026-12-02, Pankaj): a GRN search + select on the
first row with Model Name and Brand; Apply moves every selected tag to that
GRN (fixes tags an upload mapped to the wrong GRN through its invoice)."""
import uuid

from tests.test_customise_ram_storage import _run, ROOT
from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)


def _q(sql):
    return _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        r = await db.execute(text(\"\"\"{sql}\"\"\"))
        await db.commit()
        try: print(r.scalar())
        except Exception: pass
asyncio.run(main())
""")


def test_customise_grn_row_and_move(app_client, make_user):  # noqa: F811
    bcs = ["ITCGRN" + uuid.uuid4().hex[:8].upper() for _ in range(2)]
    lot = _q("select id from lots limit 1")
    for bc in bcs:
        _q(f"insert into devices (id, barcode, lot_id, current_stage, grn_number, brand, model) "
           f"values ('{uuid.uuid4()}', '{bc}', '{lot}', 'stock_in', 'ZZ-GRN-132', 'HP', 'X')")
    try:
        u, pw = make_user("admin")
        _login(app_client, u, pw)
        m = app_client.get("/devices").text.split('id="customiseForm"', 1)[1]
        first_row = m[m.index('name="model_name"'):m.index('name="device_type"')]
        assert 'name="brand"' in first_row and 'name="grn_number" id="customiseGrn"' in first_row
        assert "data-search" in first_row.split('id="customiseGrn"', 1)[1][:80]
        csrf = app_client.cookies.get("csrf_token") or "dummy"
        r = app_client.post("/iqc/bulk-apply-grade-type", data={
            "csrf_token": csrf, "barcodes": bcs, "return_to": "/devices", "grn_number": "ZZ-GRN-123"},
            headers={"X-CSRF-Token": csrf}, follow_redirects=False)
        assert r.status_code == 302 and "error" not in r.headers["location"], r.headers.get("location")
        got = _q("select string_agg(distinct grn_number, ',') from devices where barcode in ('" + "','".join(bcs) + "')")
        assert got == "ZZ-GRN-123", got
    finally:
        _q("delete from devices where barcode in ('" + "','".join(bcs) + "')")
