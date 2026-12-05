"""Data Security Checklist (2026-12-05): an upload floor for every route (A6 /
B3) and HTTPS hardening (A11 / C1 / E1).

- Any multipart upload with a file type outside the allowed list (HTML, SVG,
  EXE, ...) is refused before the route runs: a form goes back with ?error=,
  a fetch call gets JSON. Too-big uploads get 413. Good files pass through.
- Accounts documents: PDF / image only, 10 MB.
- Uploaded files that aren't a PDF or plain image download (attachment +
  CSP sandbox), so an old .html upload can't run as a page.
- Over HTTPS (X-Forwarded-Proto: https) every cookie gets Secure and the
  response gets Strict-Transport-Security; plain HTTP is unchanged.
"""
import asyncio
import io
import os
import uuid

import pytest
from fastapi import HTTPException

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)


def _post_file(client, path, name, data, **headers):
    csrf = client.cookies.get("csrf_token") or "x"
    return client.post(path, data={"csrf_token": csrf}, files={"file": (name, data)},
                       headers={"referer": "http://testserver/devices?x=1", **headers}, follow_redirects=False)


def test_bad_type_refused_on_any_upload_route(app_client, make_user):  # noqa: F811
    u, p = make_user("admin")
    _login(app_client, u, p)
    for path in ("/devices/upload-tags", "/grn/upload", "/accounts/customer-receipts/bulk-upload"):
        r = _post_file(app_client, path, "page.html", b"<script>alert(1)</script>")
        assert r.status_code == 303, (path, r.status_code)
        assert r.headers["location"].startswith("/devices?x=1&error="), r.headers["location"]
        assert "page.html" in r.headers["location"]
    r = _post_file(app_client, "/grn/upload", "x.svg", b"<svg/>", **{"x-csrf-token": "x"})
    assert r.status_code == 400 and r.json()["ok"] is False and "x.svg" in r.json()["error"]


def test_too_big_refused_and_good_file_passes(app_client, make_user, monkeypatch):  # noqa: F811
    import utils.upload_guard as g
    u, p = make_user("admin")
    _login(app_client, u, p)
    monkeypatch.setattr(g, "MAX_BYTES", 2000)
    r = _post_file(app_client, "/devices/upload-tags", "big.csv", b"a" * 5000, **{"x-csrf-token": "x"})
    assert r.status_code == 413 and "too large" in r.json()["error"]
    monkeypatch.setattr(g, "MAX_BYTES", 25 * 1024 * 1024)
    r = _post_file(app_client, "/devices/upload-tags", "ok.csv", b"barcode\n")
    loc = r.headers.get("location", "")
    assert "allowed file types" not in loc and "too large" not in loc, (r.status_code, loc)


def test_guard_only_reads_part_headers():
    from utils.upload_guard import problem
    ct = "multipart/form-data; boundary=XyZ"
    body = (b'--XyZ\r\nContent-Disposition: form-data; name="file"; filename="a.csv"\r\n\r\n'
            b'filename="evil.html"\r\n--XyZ--\r\n')
    assert problem("/x", body, ct) is None                     # text inside the file is not a header
    bad = body.replace(b'filename="a.csv"', b'filename="a.exe"')
    assert "a.exe" in problem("/x", bad, ct)
    svg = body.replace(b'filename="a.csv"', b'filename="d.svg"')
    assert problem("/x", svg, ct) and problem("/qa/workflow/stage/upload", svg, ct) is None


class _Up:
    def __init__(self, name, data):
        self.filename, self._b = name, io.BytesIO(data)

    async def read(self, n=-1):
        return self._b.read(n)


def test_accounts_documents_pdf_or_image_only():
    from routers.accounts import _save_upload
    with pytest.raises(HTTPException) as e:
        asyncio.run(_save_upload(_Up("sheet.xlsx", b"x")))
    assert e.value.status_code == 400 and "sheet.xlsx" in e.value.detail
    with pytest.raises(HTTPException):
        asyncio.run(_save_upload(_Up("big.pdf", b"x" * (10 * 1024 * 1024 + 1))))
    name = asyncio.run(_save_upload(_Up("proof.pdf", b"%PDF-1.4")))
    from routers.accounts import UPLOADS_DIR
    os.remove(os.path.join(UPLOADS_DIR, "accounts", name))


def test_uploaded_html_downloads_sandboxed(app_client, make_user):  # noqa: F811
    import main
    u, p = make_user("admin")
    _login(app_client, u, p)
    name = f"t_{uuid.uuid4().hex[:8]}"
    base = os.path.join(main.BASE_DIR, "uploads")
    paths = {ext: os.path.join(base, name + ext) for ext in (".html", ".pdf")}
    open(paths[".html"], "w").write("<script>alert(1)</script>")
    open(paths[".pdf"], "wb").write(b"%PDF-1.4")
    try:
        r = app_client.get(f"/uploads/{name}.html")
        assert r.status_code == 200
        assert r.headers["content-disposition"] == "attachment"
        assert "sandbox" in r.headers["content-security-policy"]
        r = app_client.get(f"/uploads/{name}.pdf")
        assert "content-disposition" not in r.headers or "attachment" not in r.headers["content-disposition"]
    finally:
        for f in paths.values():
            os.remove(f)


def test_https_cookies_secure_and_hsts(app_client, make_user):  # noqa: F811
    u, p = make_user("admin")
    r = app_client.get("/auth/login")
    assert "strict-transport-security" not in r.headers
    assert all("secure" not in c.lower() for c in r.headers.get_list("set-cookie"))
    h = {"x-forwarded-proto": "https"}
    r = app_client.get("/auth/login", headers=h)
    assert r.headers["strict-transport-security"].startswith("max-age=")
    # Log in over HTTPS (a Secure cookie is never sent back over plain http).
    from fastapi.testclient import TestClient
    import main
    c = TestClient(main.app, base_url="https://testserver")
    c.get("/auth/login")
    r = c.post("/auth/login", data={"username": u, "password": p, "csrf_token": c.cookies.get("csrf_token") or "x"},
               follow_redirects=False)
    cookies = r.headers.get_list("set-cookie")
    assert any(c.startswith("access_token=") for c in cookies), cookies
    assert all("; secure" in c.lower() for c in cookies), cookies
    assert r.headers["strict-transport-security"].startswith("max-age=")
