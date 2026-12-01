"""Perform Audit "Upload Tag" (2026-12-01, Pankaj): no longer admin only —
anyone who can record audits on the page (Validate) can upload a tag file."""
from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)


def test_non_admin_sees_and_uses_upload(app_client, make_user):  # noqa: F811
    u, p = make_user("sales")            # sales: Physical Audits view + add, not admin
    _login(app_client, u, p)
    html = app_client.get("/audits").text
    assert 'id="auditUploadMode"' in html and 'id="auditUploadBtn"' in html
    assert 'hidden type="button" id="auditUploadBtn"' not in html      # Submit not hidden
    csrf = app_client.cookies.get("csrf_token") or "dummy"
    r = app_client.post("/audits/upload", data={"csrf_token": csrf, "report_date": "2026-12-01",
                                                "my_stage": "grn_receipt", "my_location_id": ""},
                        files={"file": ("tags.txt", b"ITNOPE1\n", "text/plain")},
                        headers={"X-CSRF-Token": csrf}, follow_redirects=False)
    assert r.status_code == 200, (r.status_code, r.text[:200])
    assert r.json()["error"] == "Select Audit/Physical Location first."   # reached the route, not refused


def test_records_filter_defaults_to_today(app_client, make_user):  # noqa: F811
    from datetime import date
    u, p = make_user("admin")
    _login(app_client, u, p)
    html = app_client.get("/audits").text
    assert f'id="auditRecordsDateFilter" class="form-control form-control-sm" style="width:auto"\n                 value="{date.today().isoformat()}"' in html


def test_upload_has_no_tag_limit():
    import pathlib
    src = (pathlib.Path(__file__).resolve().parent.parent / "routers/physical_audits.py").read_text(encoding="utf-8")
    assert "5,000 or fewer" not in src


def test_upload_finds_barcode_column():
    """A GRN sheet: Entity first (blank), tags under "barcode", blank rows after."""
    from routers.physical_audits import _tags_from_upload
    raw = b"entity,barcode,serial_no\n,T100,S1\n,t200,S2\n,,\n,,\n"
    assert _tags_from_upload("New_GRN.csv", raw) == ["T100", "t200"]
    assert _tags_from_upload("tags.txt", b"A1\nA2\n") == ["A1", "A2"]           # no header: first column
