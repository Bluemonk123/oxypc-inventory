"""Bulk Deactivate on User Management (2026-12-01, Pankaj): ticked users get
status=False (soft, re-enable from Edit), your own account is skipped, one
USER_DISABLED audit row per user."""
import pathlib
import sys

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.test_sale_company_resolution import _run

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)


def _users(names):
    out = _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
import models  # noqa
from sqlalchemy import select, func
from database import AsyncSessionLocal
from models.user import User
from models.engines import AuditLog
async def main():
    async with AsyncSessionLocal() as db:
        for n in {names!r}:
            u = (await db.execute(select(User).where(User.username == n))).scalar_one()
            a = (await db.execute(select(func.count()).select_from(AuditLog).where(
                AuditLog.action == "USER_DISABLED", AuditLog.record_id == str(u.id)))).scalar()
            print(n, u.id, u.status, a)
asyncio.run(main())
""")
    return {ln.split()[0]: ln.split()[1:] for ln in out.splitlines() if ln.strip()}


def test_bulk_deactivate(app_client, make_user):  # noqa: F811
    admin, pw = make_user("admin")
    t1, p1 = make_user("sales")
    t2, _ = make_user("sales")
    ids = _users([admin, t1, t2])
    # t1 is logged in on another browser before being deactivated.
    from fastapi.testclient import TestClient
    import main
    other = TestClient(main.app)
    _login(other, t1, p1)
    assert other.get("/dashboard", follow_redirects=False).status_code != 302 or \
        "/auth/login" not in other.get("/dashboard", follow_redirects=False).headers.get("location", "")
    _login(app_client, admin, pw)
    html = app_client.get("/admin/users").text
    assert 'id="bulkDeactBtn"' in html and f'value="{ids[t1][0]}"' in html
    assert f'class="form-check-input user-sel" value="{ids[admin][0]}"' not in html   # no box for yourself
    csrf = app_client.cookies.get("csrf_token") or "dummy"
    r = app_client.post("/admin/users/bulk-deactivate", data={
        "csrf_token": csrf, "user_ids": [ids[t1][0], ids[t2][0], ids[admin][0]]}, follow_redirects=False)
    assert r.status_code == 302, r.text[:300]
    assert "2+users+deactivated" in r.headers["location"] and "1+skipped" in r.headers["location"]
    after = _users([admin, t1, t2])
    assert after[t1][1] == "False" and after[t2][1] == "False" and after[admin][1] == "True"
    assert after[t1][2] == "1" and after[t2][2] == "1"
    # t1's next action ends the session: back to login with the reason, cookie cleared.
    r = other.get("/dashboard", follow_redirects=False)
    assert r.status_code in (302, 303) and r.headers["location"].startswith("/auth/login?error=Your+account+has+been+deactivated")
    assert "access_token=;" in r.headers.get("set-cookie", "")
    csrf_o = other.cookies.get("csrf_token") or "dummy"
    r = other.post("/admin/users/bulk-deactivate", data={"csrf_token": csrf_o}, follow_redirects=False)
    assert r.status_code in (302, 303) and "/auth/login" in r.headers["location"]
    # Nothing ticked: refused with a message.
    r = app_client.post("/admin/users/bulk-deactivate", data={"csrf_token": csrf}, follow_redirects=False)
    assert "Select+at+least+one+user" in r.headers["location"]
