"""Idle logout after 3 hours (E3) and own password after an admin reset (D2),
2026-11-29. Runs in its own process against the local database and removes
its rows.

Idle: a login whose last activity is 3h+ ago is sent to the login page (JSON
calls get 401); recent activity passes and refreshes the stamp; background
polling does not refresh it; a forged stamp counts as no stamp.
Set password: after an admin reset every page goes to /auth/set-password (no
current password asked); mismatch, weak and same-as-admin passwords are
refused; a good one saves, clears the flag and opens the app.
"""
import json
import pathlib
import subprocess
import sys

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)


def test_idle_logout_and_set_password_after_reset():
    r = subprocess.run([sys.executable, "-c", f"""
import asyncio, json, sys, time, uuid
from datetime import timedelta
sys.path.insert(0, r"{ROOT}")
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select, text
from main import app
from database import AsyncSessionLocal
from models.user import User, UserRole
from auth.dependencies import create_access_token, hash_password, get_current_user, verify_password
from config import ACCESS_TOKEN_EXPIRE_MINUTES
from utils import idle_session as idl
from jose import jwt

out = {{}}
UN = "zzidle" + uuid.uuid4().hex[:6]
TEMP = "Temp2026abc"

def tok(age_secs=0):
    t = create_access_token({{"sub": UN, "role": "admin"}},
                            timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES) - timedelta(seconds=age_secs))
    return t, jwt.get_unverified_claims(t)["jti"]

async def main():
    async with AsyncSessionLocal() as db:
        db.add(User(username=UN, full_name="ZZ Idle", role=UserRole.admin, password_hash=hash_password(TEMP), status=True))
        await db.commit()
        uid = (await db.execute(select(User.id).where(User.username == UN))).scalar_one()
        admin = (await db.execute(select(User).where(User.role == UserRole.admin, User.status == True,
                                                     User.username != UN))).scalars().first()
    try:
        T = ASGITransport(app=app)
        # ---------- idle ----------
        t, j = tok()
        async with AsyncClient(transport=T, base_url="http://t") as c:
            c.cookies.set("access_token", t)
            r = await c.get("/dashboard")
            out["fresh_no_stamp"] = (r.status_code, idl.COOKIE in r.cookies)
        async with AsyncClient(transport=T, base_url="http://t") as c:
            c.cookies.set("access_token", t); c.cookies.set(idl.COOKIE, idl.stamp(j, time.time() - idl.IDLE_MINUTES * 60 - 30))
            r = await c.get("/dashboard")
            out["idle_page"] = (r.status_code, r.headers.get("location", "")[:40])
            r = await c.get("/devices/api/brief?barcode=x", headers={{"accept": "application/json"}})
            out["idle_json"] = r.status_code
        async with AsyncClient(transport=T, base_url="http://t") as c:
            c.cookies.set("access_token", t); c.cookies.set(idl.COOKIE, idl.stamp(j, time.time() - idl.IDLE_MINUTES * 30))
            r = await c.get("/dashboard")
            out["active_page"] = (r.status_code, idl.COOKIE in r.cookies)
            r = await c.get("/notifications/unread-count")
            out["poll_refresh"] = idl.COOKIE in r.cookies
        t4, j4 = tok(age_secs=idl.IDLE_MINUTES * 60 + 3600)   # login older than the idle limit
        async with AsyncClient(transport=T, base_url="http://t") as c:
            c.cookies.set("access_token", t4)
            out["old_login_no_stamp"] = (await c.get("/dashboard")).status_code
            c.cookies.set(idl.COOKIE, str(int(time.time())) + ".forged")
            out["forged_stamp"] = (await c.get("/dashboard")).status_code
        # ---------- admin reset -> set own password ----------
        async def ca(): return admin
        app.dependency_overrides[get_current_user] = ca
        async with AsyncClient(transport=T, base_url="http://t") as c:
            c.cookies.set("csrf_token", "t")
            r = await c.post(f"/admin/users/{{uid}}/reset-password", data={{"new_password": TEMP, "csrf_token": "t"}},
                             headers={{"X-CSRF-Token": "t"}})
            out["reset"] = r.status_code
        app.dependency_overrides.clear()
        t, j = tok()
        async with AsyncClient(transport=T, base_url="http://t") as c:
            c.cookies.set("access_token", t); c.cookies.set("csrf_token", "t")
            r = await c.get("/dashboard")
            out["forced"] = (r.status_code, r.headers.get("location"))
            page = await c.get("/auth/set-password")
            out["page"] = (page.status_code, "current_password" in page.text, "new_password" in page.text)
            post = lambda a, b: c.post("/auth/set-password", data={{"new_password": a, "confirm_password": b, "csrf_token": "t"}})
            out["mismatch"] = "do not match" in (await post("Good2026xyz", "Good2026xy")).text
            out["weak"] = (await post("abc", "abc")).status_code == 200
            out["same_as_admin"] = "different password" in (await post(TEMP, TEMP)).text
            r = await post("Good2026xyz", "Good2026xyz")
            out["saved"] = (r.status_code, r.headers.get("location"))
            out["after"] = (await c.get("/dashboard")).status_code
        async with AsyncSessionLocal() as db:
            u = (await db.execute(select(User).where(User.username == UN))).scalar_one()
            out["new_pw_ok"] = verify_password("Good2026xyz", u.password_hash)
            out["flag_left"] = (await db.execute(text("select count(*) from app_settings where key = :k"),
                                                 {{"k": "pwreset:" + str(uid)}})).scalar()
    finally:
        app.dependency_overrides.clear()
        async with AsyncSessionLocal() as db:
            await db.execute(text("delete from app_settings where key = :k"), {{"k": "pwreset:" + str(uid)}})
            await db.execute(text("delete from login_logs where user_id = :u"), {{"u": uid}})
            await db.execute(text("delete from users where id = :u"), {{"u": uid}})
            await db.commit()

asyncio.run(main())
print("RESULT" + json.dumps(out))
"""], capture_output=True, text=True, cwd=ROOT, timeout=600)
    line = [l for l in r.stdout.splitlines() if l.startswith("RESULT")]
    assert line, r.stderr[-3000:]
    o = json.loads(line[-1][6:])
    assert o["fresh_no_stamp"] == [200, True], o
    assert o["idle_page"][0] == 302 and o["idle_page"][1].startswith("/auth/login?error="), o
    assert o["idle_json"] == 401, o
    assert o["active_page"] == [200, True] and o["poll_refresh"] is False, o
    assert o["old_login_no_stamp"] == 302 and o["forged_stamp"] == 302, o
    assert o["reset"] == 302, o
    assert o["forced"][0] in (302, 303) and o["forced"][1] == "/auth/set-password", o
    assert o["page"] == [200, False, True], o
    assert o["mismatch"] and o["weak"] and o["same_as_admin"], o
    assert o["saved"][0] == 302 and o["saved"][1] != "/auth/set-password", o
    assert o["after"] == 200 and o["new_pw_ok"] is True and o["flag_left"] == 0, o
