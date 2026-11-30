"""MFA / 2-Step Login (2026-11-29).

- All roles off by default: a user logs in with the password only.
- Role switched on in Master Data → MFA: login goes to the one-time setup
  (QR), a correct code turns it on, shows 10 backup codes and starts the
  session; next login asks for the code; a wrong code is refused.
- "Remember this computer" skips the code next time.
- A backup code works once.
- Admin Reset clears the setup; switching the role off restores password-only.
Runs in its own process against the local database and removes its rows.
"""
import json
import pathlib
import subprocess
import sys

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)


def test_mfa_two_step_login_flow():
    r = subprocess.run([sys.executable, "-c", f"""
import asyncio, json, re, sys, uuid
sys.path.insert(0, r"{ROOT}")
import pyotp
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select, text
from main import app
from database import AsyncSessionLocal
from models.user import User, UserRole
from auth.dependencies import hash_password, get_current_user
from services import mfa

ROLE = "sales"
UNAME = "zzmfa_" + uuid.uuid4().hex[:6]
out = {{}}

async def login(c, extra_cookies=None):
    c.cookies.set("csrf_token", "t")
    for k, v in (extra_cookies or {{}}).items():
        c.cookies.set(k, v)
    r = await c.post("/auth/login", data={{"username": UNAME, "password": "Pw-12345", "csrf_token": "t"}})
    return r

async def user_row():
    async with AsyncSessionLocal() as db:
        return (await db.execute(select(User).where(User.username == UNAME))).scalar_one()

async def main():
    async with AsyncSessionLocal() as db:
        admin = (await db.execute(select(User).where(User.role == UserRole.admin, User.status == True))).scalars().first()
        before_roles = await mfa.mfa_roles(db)
        db.add(User(username=UNAME, full_name="ZZ MFA", password_hash=hash_password("Pw-12345"), role=ROLE, status=True))
        await db.commit()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            await mfa_off(c, admin)
            r = await login(c)
            out["off_login"] = (r.status_code, r.headers.get("location"), "access_token" in r.cookies)

            await toggle(c, admin, True)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            r = await login(c)
            out["on_login"] = (r.status_code, r.headers.get("location"), "access_token" in r.cookies)
            page = await c.get("/auth/mfa/setup")
            out["setup_page"] = (page.status_code, "<svg" in page.text)
            raw = mfa.decrypt_secret((await user_row()).mfa_secret)
            bad = await c.post("/auth/mfa/setup", data={{"code": "000000", "csrf_token": "t"}})
            out["setup_bad"] = "not right" in bad.text
            ok = await c.post("/auth/mfa/setup", data={{"code": pyotp.TOTP(raw).now(), "csrf_token": "t"}})
            codes = re.findall(r"<div>([0-9A-F]{{4}}-[0-9A-F]{{4}})</div>", ok.text)
            out["setup_ok"] = (ok.status_code, len(codes), "access_token" in ok.cookies)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            r = await login(c)
            out["second_login"] = r.headers.get("location")
            w = await c.post("/auth/mfa", data={{"code": "123456", "csrf_token": "t"}})
            out["wrong_code"] = (w.status_code, "not right" in w.text, "access_token" in w.cookies)
            g = await c.post("/auth/mfa", data={{"code": pyotp.TOTP(raw).now(), "remember": "1", "csrf_token": "t"}})
            out["right_code"] = (g.status_code, "access_token" in g.cookies, "mfa_trust" in g.cookies)
            trust = g.cookies.get("mfa_trust")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            r = await login(c, {{"mfa_trust": trust}})
            out["trusted_login"] = ("access_token" in r.cookies, r.headers.get("location") != "/auth/mfa")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            await login(c)
            b1 = await c.post("/auth/mfa", data={{"code": codes[0], "csrf_token": "t"}})
            out["backup_once"] = "access_token" in b1.cookies
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            await login(c)
            b2 = await c.post("/auth/mfa", data={{"code": codes[0], "csrf_token": "t"}})
            out["backup_reused"] = "access_token" in b2.cookies
            out["codes_left"] = mfa.backup_codes_left(await user_row())
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            async def cu(): return admin
            app.dependency_overrides[get_current_user] = cu
            c.cookies.set("csrf_token", "t")
            u = await user_row()
            tab = await c.get("/admin/master?main_tab=mfa")
            out["tab"] = (tab.status_code, "MFA (2-Step Login)" in tab.text, UNAME in tab.text)
            rs = await c.post(f"/admin/master/mfa/reset/{{u.id}}", data={{"csrf_token": "t"}}, headers={{"X-CSRF-Token": "t"}})
            app.dependency_overrides.clear()
            u = await user_row()
            out["reset"] = (rs.status_code, u.mfa_enabled, u.mfa_secret is None)
            await toggle(c, admin, False)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            r = await login(c)
            out["off_again"] = "access_token" in r.cookies
    finally:
        async with AsyncSessionLocal() as db:
            await mfa.set_mfa_roles(db, before_roles, "test")
            uid = (await db.execute(text("select id from users where username = :u"), {{"u": UNAME}})).scalar()
            for t in ("login_logs", "audit_logs"):
                try:
                    col = "user_id" if t == "login_logs" else "record_id"
                    await db.execute(text(f"delete from {{t}} where {{col}} = :v"), {{"v": uid if t == "login_logs" else str(uid)}})
                except Exception:
                    await db.rollback()
            await db.execute(text("delete from app_settings where key like 'revoked:%' and updated_by = :u"), {{"u": UNAME}})
            await db.execute(text("delete from users where username = :u"), {{"u": UNAME}})
            await db.commit()

async def toggle(_c, admin, on):
    async def cu(): return admin
    app.dependency_overrides[get_current_user] = cu
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:   # clean cookies
        c.cookies.set("csrf_token", "t")
        r = await c.post("/admin/master/mfa/roles", data={{"role": ROLE, "enabled": "1" if on else "0", "csrf_token": "t"}},
                         headers={{"X-CSRF-Token": "t"}})
    app.dependency_overrides.clear()
    assert r.status_code == 200, r.text

async def mfa_off(c, admin):
    await toggle(c, admin, False)

asyncio.run(main())
print("RESULT" + json.dumps(out))
"""], capture_output=True, text=True, cwd=ROOT, timeout=600)
    line = [l for l in r.stdout.splitlines() if l.startswith("RESULT")]
    assert line, r.stderr[-3000:]
    o = json.loads(line[-1][6:])
    assert o["off_login"][2] is True, o                       # off by default → password only
    assert o["on_login"][1] == "/auth/mfa/setup" and o["on_login"][2] is False, o
    assert o["setup_page"] == [200, True], o
    assert o["setup_bad"] is True, o
    assert o["setup_ok"] == [200, 10, True], o
    assert o["second_login"] == "/auth/mfa", o
    assert o["wrong_code"] == [200, True, False], o
    assert o["right_code"] == [302, True, True], o
    assert o["trusted_login"] == [True, True], o
    assert o["backup_once"] is True and o["backup_reused"] is False and o["codes_left"] == 9, o
    assert o["tab"] == [200, True, True], o
    assert o["reset"] == [303, False, True], o
    assert o["off_again"] is True, o
