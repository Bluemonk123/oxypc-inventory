"""Exports with more than 1,000 tags (2026-12-01, Pankaj): All Inventory's
"Export" of ticked tags failed with HTTP 400 — one form field per tag, and
the server reads at most 1,000 fields. Tags now go as one joined field."""
import pathlib
import re
import sys

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def test_templates_send_one_joined_field():
    lst = (ROOT / "templates/devices/list.html").read_text(encoding="utf-8")
    assert "fd.append('barcodes_csv', Array.from(devicesSelected).join(','))" in lst
    assert "forEach(function(bc){ fd.append('barcodes', bc); })" not in lst
    for f in ("templates/sales/ready_list.html", "templates/sales/ready_lots.html"):
        t = (ROOT / f).read_text(encoding="utf-8")
        assert "name: 'barcodes_csv', value: tags.join(',')" in t
        assert "tags.forEach(function (bc) { $('<input>')" not in t
    iqc = (ROOT / "templates/iqc/list.html").read_text(encoding="utf-8")
    assert "barcodes.forEach(function(bc){\n    $('<input>')" not in iqc


def test_no_export_caps_left():
    for f in ("routers/reports.py", "routers/sales.py", "routers/part_sales.py", "routers/sales_coordinator.py"):
        src = (ROOT / f).read_text(encoding="utf-8")
        assert "TRUNCATED" not in src and "limit(MAX_EXPORT_ROWS)" not in src and "limit(EXPORT_CAP)" not in src, f


def test_post_1500_tags(app_client, make_user):  # noqa: F811
    u, p = make_user("admin")
    _login(app_client, u, p)
    csrf = app_client.cookies.get("csrf_token") or "dummy"
    tags = ",".join(f"ITNOPE{i:05d}" for i in range(1500))
    r = app_client.post("/devices/export", data={"csrf_token": csrf, "barcodes_csv": tags})
    assert r.status_code == 200, r.text[:300]
    r = app_client.post("/trash/bulk/devices/check", data={"csrf_token": csrf, "barcodes": tags})
    assert r.status_code == 200 and r.json()["selected"] == 1500
    # One field per tag also works now (main.py raised the 1,000-field form limit).
    many = [("csrf_token", csrf)] + [("barcodes", f"ITNOPE{i:05d}") for i in range(1500)]
    body = "&".join(f"{k}={v}" for k, v in many)
    r = app_client.post("/devices/export", content=body,
                        headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 200
