"""Register Devices retired (2026-12-02, Pankaj): it created tags with no IQC
record. The Lot page has no "Add Tag" button, its page sends you back to the
Lot, and its save actions refuse (410) — nothing is created."""
from tests.test_customise_grn import _q
from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)


def test_register_devices_is_closed(app_client, make_user):  # noqa: F811
    lot = _q("select id from lots where is_trashed is not true limit 1")
    u, pw = make_user("admin")
    _login(app_client, u, pw)
    assert f'href="/lots/{lot}/register"' not in app_client.get(f"/lots/{lot}").text
    r = app_client.get(f"/lots/{lot}/register", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith(f"/lots/{lot}?error=")
    csrf = app_client.cookies.get("csrf_token") or "dummy"
    r = app_client.post(f"/lots/{lot}/register-device", data={"csrf_token": csrf, "barcode": "ZZRETIRED1"},
                        headers={"X-CSRF-Token": csrf})
    assert r.status_code == 410
    assert _q("select count(*) from devices where barcode = 'ZZRETIRED1'") == "0"
