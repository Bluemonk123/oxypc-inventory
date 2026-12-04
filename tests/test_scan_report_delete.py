"""Physical Audits Scan Reports (2026-12-04, Pankaj): the Delete button
permanently removes a Report Date's scans (audit records + scanned tags) and
its saved Scan Done report, writes an audit log first, and isn't gated on the
Delete permission — anyone who can open Physical Audits may use it."""
from tests.test_customise_grn import _q
from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)

DAY = "2031-02-11"


def _cleanup():
    _q(f"delete from audit_record_items where audit_record_id in (select id from audit_records where report_date = '{DAY}')")
    _q(f"delete from audit_records where report_date = '{DAY}'")
    _q(f"delete from app_settings where key = 'audit_scan_done:{DAY}'")


def test_delete_scan_report(app_client, make_user):  # noqa: F811
    show = _q("select id from storage_locations where zone = 'showroom' limit 1")
    if not show or show == "None":
        return
    _cleanup()
    try:
        u, pw = make_user("admin")
        _login(app_client, u, pw)
        csrf = app_client.cookies.get("csrf_token") or "dummy"
        H = {"X-CSRF-Token": csrf}
        base = {"report_date": DAY, "my_stage": "ready_to_sale", "my_location_id": show,
                "my_entity": "OxyPC Computers", "csrf_token": csrf}
        for bc in ("ZZ-SRDEL-1", "ZZ-SRDEL-2"):
            assert app_client.post("/audits/submit", data={**base, "barcode": bc}, headers=H).json()["ok"]
        assert app_client.post("/audits/scan-done", data={"report_date": DAY, "csrf_token": csrf}, headers=H).json()["ok"]
        assert _q(f"select count(*) from audit_records where report_date = '{DAY}'") != "0"

        page = app_client.get("/audits").text
        assert "sr-del" in page and "/audits/scan-reports/delete" in page

        r = app_client.post("/audits/scan-reports/delete", data={"report_date": DAY, "csrf_token": csrf}, headers=H)
        assert r.status_code == 200 and r.json()["ok"] and r.json()["deleted_tags"] == 2
        assert _q(f"select count(*) from audit_records where report_date = '{DAY}'") == "0"
        assert _q(f"select count(*) from app_settings where key = 'audit_scan_done:{DAY}'") == "0"
        assert _q("select count(*) from audit_logs where action = 'PHYSICAL_AUDIT_REPORT_DELETED' "
                  f"and record_id = '{DAY}'") != "0"
        rows = app_client.get("/audits/scan-reports", params={"date_from": DAY, "date_to": DAY}).json()["reports"]
        assert rows == []

        # Nothing left: a second delete says so
        r = app_client.post("/audits/scan-reports/delete", data={"report_date": DAY, "csrf_token": csrf}, headers=H)
        assert r.status_code == 404 and not r.json()["ok"]

        # Not gated on the Delete permission
        from auth.route_actions import ROUTE_ACTIONS
        assert ROUTE_ACTIONS[("POST", "/audits/scan-reports/delete")] is None
    finally:
        _q(f"delete from audit_logs where action = 'PHYSICAL_AUDIT_REPORT_DELETED' and record_id = '{DAY}'")
        _cleanup()
