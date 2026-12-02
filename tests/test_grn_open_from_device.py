"""Device Detail GRN number link (2026-12-02, Pankaj) opens GRN Detail
(/grn/open?number= -> /grn/view/<id>); an unknown number falls back to the
GRN list with the number highlighted."""
import uuid

from tests.test_customise_grn import _q
from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)


def test_grn_link_opens_grn_detail(app_client, make_user):  # noqa: F811
    sfx = uuid.uuid4().hex[:6].upper()
    gid, num, bc = str(uuid.uuid4()), "ZZOPEN" + sfx, "ZZGO" + sfx
    lot = _q("select id from lots where is_trashed is not true limit 1")
    _q(f"insert into grn_imports (id, grn_number, entity, is_deleted, created_at) values "
       f"('{gid}', '{num}', 'OxyPC Computers', false, now())")
    _q(f"insert into devices (id, barcode, lot_id, current_stage, grn_number, is_active, is_trashed) "
       f"values ('{uuid.uuid4()}', '{bc}', '{lot}', 'stock_in', '{num}', true, false)")
    try:
        u, pw = make_user("admin")
        _login(app_client, u, pw)
        assert f'href="/grn/open?number={num}"' in app_client.get(f"/devices/{bc}").text
        r = app_client.get(f"/grn/open?number={num.lower()}", follow_redirects=False)
        assert r.status_code == 302 and r.headers["location"] == f"/grn/view/{gid}"
        r = app_client.get("/grn/open?number=NO-SUCH-GRN-" + sfx, follow_redirects=False)
        assert r.headers["location"] == "/grn?highlight=NO-SUCH-GRN-" + sfx
    finally:
        _q(f"delete from devices where barcode = '{bc}'")
        _q(f"delete from grn_imports where id = '{gid}'")
