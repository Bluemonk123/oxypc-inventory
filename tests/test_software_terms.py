"""Software Terms pages (2026-11-29): view for every user, add / edit / delete
only for admin (or a role explicitly given Software Terms), public pages
readable without login, typed text can never become a script.
Runs in its own process against the local database; restores what it touched."""
import json
import pathlib
import subprocess
import sys

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)


def test_software_terms_view_edit_public_add_delete():
    r = subprocess.run([sys.executable, "-c", f"""
import asyncio, json, sys
sys.path.insert(0, r"{ROOT}")
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select, text
from main import app
from database import AsyncSessionLocal
from models.user import User, UserRole
from auth.dependencies import get_current_user

out = {{}}
async def main():
    async with AsyncSessionLocal() as db:
        saved = {{k: v for k, v in (await db.execute(text("select key, value from app_settings where key = 'terms_pages' or key like 'terms:%'"))).all()}}
        admin = (await db.execute(select(User).where(User.role == UserRole.admin, User.status == True))).scalars().first()
        low = (await db.execute(select(User).where(User.role == UserRole.telecaller, User.status == True))).scalars().first()
    try:
        T = ASGITransport(app=app)
        async def ca(): return admin
        app.dependency_overrides[get_current_user] = ca
        async with AsyncClient(transport=T, base_url="http://t") as c:
            c.cookies.set("csrf_token", "t"); H = {{"X-CSRF-Token": "t"}}
            r = await c.get("/terms/privacy-terms")
            out["view"] = (r.status_code, "Privacy notice" in r.text, "Built-in draft" in r.text)
            out["sidebar"] = all(s in r.text for s in ("Software Terms", "/terms/data-grievance", "/terms/software-policies"))
            r = await c.post("/terms/privacy-terms/save", headers=H, data={{"csrf_token": "t", "title": "Privacy Terms",
                             "icon": "bi-file-earmark-lock", "public": "1", "text": "# Hello\\n<script>alert(1)</script> **ok**"}})
            out["save"] = r.status_code
            v = (await c.get("/terms/privacy-terms")).text
            out["xss_safe"] = ("<script>alert(1)</script>" not in v) and ("&lt;script&gt;" in v) and ("<strong>ok</strong>" in v)
            r = await c.post("/terms/new", headers=H, data={{"csrf_token": "t", "title": "Cookie Policy"}})
            out["add"] = (r.status_code, r.headers.get("location"))
            r = await c.post("/terms/cookie-policy/delete", headers=H, data={{"csrf_token": "t"}})
            out["delete"] = r.status_code
            out["deleted_gone"] = (await c.get("/terms/cookie-policy")).status_code
        app.dependency_overrides.clear()
        async with AsyncClient(transport=T, base_url="http://t") as c:
            out["public_ok"] = (await c.get("/terms/p/privacy-terms")).status_code
            out["public_private"] = (await c.get("/terms/p/data-safety")).status_code
            out["private_needs_login"] = (await c.get("/terms/data-safety", follow_redirects=False)).status_code
        if low:
            async def cl(): return low
            app.dependency_overrides[get_current_user] = cl
            async with AsyncClient(transport=T, base_url="http://t") as c:
                c.cookies.set("csrf_token", "t")
                out["low_view"] = (await c.get("/terms/data-safety")).status_code
                await c.post("/terms/data-safety/save", headers={{"X-CSRF-Token": "t"}},
                             data={{"csrf_token": "t", "title": "Hacked", "text": "x"}})
            app.dependency_overrides.clear()
            async with AsyncSessionLocal() as db:
                v = (await db.execute(text("select value from app_settings where key = 'terms:data-safety'"))).scalar()
                out["low_edit_blocked"] = v != "x"
    finally:
        app.dependency_overrides.clear()
        async with AsyncSessionLocal() as db:
            await db.execute(text("delete from app_settings where key = 'terms_pages' or key like 'terms:%'"))
            for k, v in saved.items():
                await db.execute(text("insert into app_settings(key, value) values (:k, :v)"), {{"k": k, "v": v}})
            await db.execute(text("delete from audit_logs where action like 'SOFTWARE_TERMS_%' and record_id in ('privacy-terms','cookie-policy','data-safety')"))
            await db.commit()
asyncio.run(main())
print("RESULT" + json.dumps(out))
"""], capture_output=True, text=True, cwd=ROOT, timeout=600)
    line = [l for l in r.stdout.splitlines() if l.startswith("RESULT")]
    assert line, r.stderr[-3000:]
    o = json.loads(line[-1][6:])
    assert o["view"][0] == 200 and o["view"][1], o
    assert o["sidebar"], o
    assert o["save"] == 302 and o["xss_safe"], o
    assert o["add"] == [302, "/terms/cookie-policy/edit"], o
    assert o["delete"] == 302 and o["deleted_gone"] == 404, o
    assert o["public_ok"] == 200 and o["public_private"] == 404, o
    assert o["private_needs_login"] in (302, 303, 401), o
    if "low_view" in o:
        assert o["low_view"] == 200 and o["low_edit_blocked"], o
