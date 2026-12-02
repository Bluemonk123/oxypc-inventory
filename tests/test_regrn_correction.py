"""Item ReGRN "Correction" (2026-12-02, Pankaj): tags put on the wrong GRN.
A normal ReGRN keeps the tags counted under the old GRN's Stocked number
(add-only); ticking Correction removes them there so they count only under
the GRN they were moved to — also when re-applied to tags already moved."""
import uuid

from tests.test_customise_grn import _q
from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)


def _stocked(grn_id):
    return _q(f"select count(*) from grn_stocked_tags where grn_id = '{grn_id}'")


def test_regrn_correction_removes_old_grn_count(app_client, make_user):  # noqa: F811
    sfx = uuid.uuid4().hex[:6].upper()
    a, b = str(uuid.uuid4()), str(uuid.uuid4())
    an, bn = "ZZA" + sfx, "ZZB" + sfx
    bcs = [f"ZZRC{sfx}{i}" for i in range(3)]
    lot = _q("select id from lots limit 1")
    _q(f"insert into grn_imports (id, grn_number, invoice_number, entity, is_deleted) values "
       f"('{a}', '{an}', 'INV-{an}', 'OxyPC Computers', false), ('{b}', '{bn}', 'INV-{bn}', 'OxyPC Computers', false)")
    for bc in bcs:
        _q(f"insert into devices (id, barcode, lot_id, current_stage, grn_number, is_active, is_trashed) "
           f"values ('{uuid.uuid4()}', '{bc}', '{lot}', 'stock_in', '{an}', true, false)")
    try:
        u, pw = make_user("admin")
        _login(app_client, u, pw)
        csrf = app_client.cookies.get("csrf_token") or "dummy"
        assert 'name="correction"' in app_client.get("/entity-movement").text
        # 1) plain ReGRN of the first 2 tags: A keeps counting them (add-only)
        r = app_client.post("/entity-movement/change-entities", data={
            "csrf_token": csrf, "tags": "\n".join(bcs[:2]), "grn_id": b},
            headers={"X-CSRF-Token": csrf}, follow_redirects=False)
        assert r.status_code == 302 and "success" in r.headers["location"], r.headers["location"]
        assert _stocked(a) == "2"   # the moved 2 stay counted under A (B is counted when its page loads)
        # 2) same tags again, now with Correction: A drops them, B keeps them
        r = app_client.post("/entity-movement/change-entities", data={
            "csrf_token": csrf, "tags": "\n".join(bcs[:2]), "grn_id": b, "correction": "1"},
            headers={"X-CSRF-Token": csrf}, follow_redirects=False)
        assert r.status_code == 302 and "removed+from+Stocked" in r.headers["location"].replace("%20", "+"), r.headers["location"]
        assert _stocked(a) == "0" and _stocked(b) == "2"
        assert _q(f"select grn_number from devices where barcode = '{bcs[0]}'") == bn
    finally:
        ids = "','".join(bcs)
        _q(f"delete from grn_stocked_tags where barcode_key in (select upper(barcode) from devices where barcode in ('{ids}'))")
        _q(f"delete from device_location_logs where device_id in (select id from devices where barcode in ('{ids}'))")
        _q(f"delete from devices where barcode in ('{ids}')")
        _q(f"delete from grn_imports where id in ('{a}', '{b}')")
