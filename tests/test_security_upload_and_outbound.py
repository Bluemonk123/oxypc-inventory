"""Data Security Checklist (2026-11-29): bad uploads (B3) and outbound-URL
guard (A5), plus logout ending the session and API docs being off.

- read_upload: too-big and wrong-type files are refused with a plain message.
- Parts list upload / Assign Social Leads import / Parts GRN: wrong type and
  too-big files are refused before anything is saved.
- net_guard: localhost, private, link-local (cloud metadata) and IPv6 loopback
  URLs are blocked; a public IP passes; OXYPC_OUTBOUND_ALLOW lets one through.
- Logout ends the session: the same cookie no longer opens a page.
- /docs and /openapi.json are off by default.
Route checks run in their own process against the local database.
"""
import asyncio
import io
import json
import pathlib
import subprocess
import sys

import pytest

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)


class _FakeUpload:
    def __init__(self, name, data):
        self.filename, self._buf = name, io.BytesIO(data)

    async def read(self, n=-1):
        return self._buf.read(n)


def test_read_upload_limits():
    from utils.uploads import read_upload, UploadRejected, CSV_EXTS, MB

    async def run():
        ok = await read_upload(_FakeUpload("a.csv", b"value\nx\n"), max_bytes=MB, allowed_exts=CSV_EXTS)
        assert ok == b"value\nx\n"
        with pytest.raises(UploadRejected, match="not allowed"):
            await read_upload(_FakeUpload("a.exe", b"x"), max_bytes=MB, allowed_exts=CSV_EXTS)
        with pytest.raises(UploadRejected, match="larger than 1 MB"):
            await read_upload(_FakeUpload("big.csv", b"x" * (MB + 1)), max_bytes=MB, allowed_exts=CSV_EXTS)
    asyncio.run(run())


@pytest.mark.parametrize("url", [
    "http://localhost/x", "http://127.0.0.1:8000/", "http://10.0.0.5/", "http://172.16.20.28:8002/",
    "http://192.168.1.100/", "http://169.254.169.254/latest/meta-data", "http://[::1]/", "ftp://8.8.8.8/",
])
def test_net_guard_blocks_internal(url):
    from utils.net_guard import check_url, BlockedURL
    with pytest.raises(BlockedURL):
        asyncio.run(check_url(url))


def test_net_guard_allows_public_and_allow_list(monkeypatch):
    from utils.net_guard import check_url
    asyncio.run(check_url("https://8.8.8.8/hook"))
    monkeypatch.setenv("OXYPC_OUTBOUND_ALLOW", "172.16.20.28")
    asyncio.run(check_url("http://172.16.20.28:8002/hook"))


def test_routes_refuse_bad_uploads_logout_and_docs():
    r = subprocess.run([sys.executable, "-c", f"""
import asyncio, json, sys
sys.path.insert(0, r"{ROOT}")
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select, text
from main import app
from database import AsyncSessionLocal
from models.user import User, UserRole
from auth.dependencies import get_current_user, create_access_token

out = {{}}
async def main():
    async with AsyncSessionLocal() as db:
        admin = (await db.execute(select(User).where(User.role == UserRole.admin, User.status == True))).scalars().first()
        grp = (await db.execute(text("select id from crm_lead_groups limit 1"))).scalar()
        before = (await db.execute(text("select count(*) from master_data where category = 'part_category'"))).scalar()
    async def cu(): return admin
    app.dependency_overrides[get_current_user] = cu
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        c.cookies.set("csrf_token", "t"); h = {{"X-CSRF-Token": "t"}}
        r = await c.post("/parts-grn/master/bulk-upload/part_category", data={{"csrf_token": "t"}},
                         files={{"file": ("list.exe", b"value\\nZZSEC", "application/octet-stream")}}, headers=h)
        # .exe never reaches the route: the upload guard refuses it first (utils/upload_guard.py, 2026-12-05)
        out["master_type"] = (r.status_code, "list.exe" in r.text)
        r = await c.post("/parts-grn/master/bulk-upload/part_category", data={{"csrf_token": "t"}},
                         files={{"file": ("list.csv", b"x" * (5 * 1024 * 1024 + 10), "text/csv")}}, headers=h)
        out["master_size"] = (r.status_code, "larger" in (r.headers.get("location") or "").replace("%20", " "))
        if grp:
            r = await c.post(f"/crm/assign-social-leads/import/{{grp}}", data={{"csrf_token": "t"}},
                             files={{"file": ("leads.xlsx", b"x", "application/octet-stream")}}, headers=h)
            out["leads_type"] = (r.status_code, "not allowed" in r.text)
        r = await c.post("/parts-grn/new", data={{"csrf_token": "t", "vendor_name": "ZZ"}},
                         files={{"invoice_file": ("inv.exe", b"MZ", "application/octet-stream")}}, headers=h)
        out["grn_type"] = (r.status_code, "inv.exe" in r.text)
        out["docs"] = [(await c.get(p)).status_code for p in ("/docs", "/openapi.json")]
    app.dependency_overrides.clear()
    tok = create_access_token({{"sub": admin.username}})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        a = (await c.get("/auth/profile", cookies={{"access_token": tok}})).status_code
        await c.post("/auth/logout", cookies={{"access_token": tok}})
        b = (await c.get("/auth/profile", cookies={{"access_token": tok}})).status_code
        out["logout"] = (a, b)
    async with AsyncSessionLocal() as db:
        out["master_unchanged"] = before == (await db.execute(text("select count(*) from master_data where category = 'part_category'"))).scalar()
        await db.execute(text("delete from app_settings where key like 'revoked:%' and updated_by = :u"), {{"u": admin.username}})
        await db.commit()
asyncio.run(main())
print("RESULT" + json.dumps(out))
"""], capture_output=True, text=True, cwd=ROOT, timeout=600)
    line = [l for l in r.stdout.splitlines() if l.startswith("RESULT")]
    assert line, r.stderr[-3000:]
    out = json.loads(line[-1][6:])
    assert out["master_type"] == [400, True], out
    assert out["master_size"] == [302, True], out
    assert out["master_unchanged"] is True
    if "leads_type" in out:
        assert out["leads_type"] == [400, True], out
    assert out["grn_type"] == [400, True], out
    assert out["docs"] == [404, 404], out
    assert out["logout"][0] == 200 and out["logout"][1] in (302, 303), out
