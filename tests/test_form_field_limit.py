"""Form field limit (2026-12-01): Customise > Stage on 3,500 ticked tags failed
with "400 Too many fields. Maximum number of fields is 1000" — one field per
tag. main.py raises the limit for every form (FastAPI Form parsing and the
direct request.form() calls)."""
import urllib.parse

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)


def test_more_than_1000_fields_accepted(app_client, make_user):  # noqa: F811
    u, p = make_user("admin")
    _login(app_client, u, p)
    csrf = app_client.cookies.get("csrf_token") or "dummy"
    fields = [("csrf_token", csrf), ("return_to", "/devices"), ("grade", "A")] + \
             [("barcodes", f"ITNOFIELD{i:05d}") for i in range(3500)]
    r = app_client.post("/iqc/bulk-apply-grade-type", content=urllib.parse.urlencode(fields),
                        headers={"Content-Type": "application/x-www-form-urlencoded", "X-CSRF-Token": csrf},
                        follow_redirects=False)
    assert r.status_code != 400 and "Too many fields" not in r.text, r.text[:200]
    assert r.status_code in (302, 303)
