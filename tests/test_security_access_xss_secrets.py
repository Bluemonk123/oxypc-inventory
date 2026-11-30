"""Data Security Checklist tests (2026-11-29): B2 wrong-user access, B5 stored
script, B7 secrets in the browser, B6 OxyQC key throttle, E4 password rule,
A1 reports entity filter as a bound parameter.

- B2: a partner can't open another partner's ticket (404), only their own;
      a low-rights staff user is refused an admin-only action.
- B5: a tag whose Model is "<script>alert(1)</script>" shows it as text on the
      tag page, never as a script.
- B7: no secret (login key, OxyQC key, DB password, WhatsApp secret) appears in
      page source or the health JSON.
- B6: after 10 wrong OxyQC keys from one IP, the next call gets 429.
- E4: weak passwords are refused by the rule.
Runs in its own process against the local database and removes its rows.
"""
import json
import pathlib
import subprocess
import sys

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)


def test_password_rule():
    from utils.password_policy import password_problem
    assert password_problem("abc12") is not None          # too short
    assert password_problem("abcdefgh") is not None       # no number
    assert password_problem("12345678") is not None       # no letter
    assert password_problem("ravi1234", "ravi1234") is not None   # same as username
    assert password_problem("Password123") is not None    # common
    assert password_problem("Tiger2026x") is None


def test_reports_entity_filter_is_bound():
    from routers.reports import _entity_filter_clause, _ent_params
    clause = _entity_filter_clause(["OxyPC Computers", "x'); DROP TABLE devices; --"])
    assert "DROP" not in clause and ":entities" in clause
    assert _ent_params({}, ["a"]) == {"entities": ["a"]}


def test_access_xss_secrets_and_key_throttle():
    r = subprocess.run([sys.executable, "-c", f"""
import asyncio, json, sys, uuid, types
sys.path.insert(0, r"{ROOT}")
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select, text
from main import app
from database import AsyncSessionLocal
from models.user import User, UserRole
from models.device import Device, DeviceStage
from models.ticket import Ticket
from auth.dependencies import get_current_user
from auth.partner_auth import get_current_partner
import config

out = {{}}
TAG = "ZZXSS" + uuid.uuid4().hex[:5].upper()
TID = "ZT" + uuid.uuid4().hex[:6].upper()
A = types.SimpleNamespace(id=uuid.uuid4(), dealer_code="ZZA" + uuid.uuid4().hex[:4], business_name="Dealer A")
B = types.SimpleNamespace(id=uuid.uuid4(), dealer_code="ZZB" + uuid.uuid4().hex[:4], business_name="Dealer B")

async def main():
    async with AsyncSessionLocal() as db:
        admin = (await db.execute(select(User).where(User.role == UserRole.admin, User.status == True))).scalars().first()
        low = (await db.execute(select(User).where(User.role == UserRole.telecaller, User.status == True))).scalars().first()
        lot = (await db.execute(text("select id from lots limit 1"))).scalar()
        db.add(Device(barcode=TAG, lot_id=lot, current_stage=DeviceStage.ready_to_sale, brand="HP",
                      model="<script>alert(1)</script>"))
        db.add(Ticket(ticket_id=TID, raised_by=f"[{{A.dealer_code}}] Ravi", feedback="my ticket"))
        await db.commit()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            for who, d in (("other", B), ("owner", A)):
                async def cp(d=d): return d
                app.dependency_overrides[get_current_partner] = cp
                out["ticket_" + who] = (await c.get(f"/partner/tickets/{{TID}}/thread")).status_code
            app.dependency_overrides.clear()
            if low:
                async def cl(): return low
                app.dependency_overrides[get_current_user] = cl
                c.cookies.set("csrf_token", "t")
                r = await c.post("/admin/master/mfa/roles", data={{"role": "sales", "enabled": "1", "csrf_token": "t"}},
                                 headers={{"X-CSRF-Token": "t"}})
                out["low_admin_action"] = r.status_code
                app.dependency_overrides.clear()
            async def ca(): return admin
            app.dependency_overrides[get_current_user] = ca
            page = await c.get(f"/devices/{{TAG}}")
            out["xss"] = (page.status_code, "<script>alert(1)</script>" in page.text, "&lt;script&gt;alert(1)&lt;/script&gt;" in page.text)
            secrets_ = [config.SECRET_KEY, config.OXYQC_API_KEY, config.WA_SECRET]
            db_pw = config.DATABASE_URL.split("://", 1)[-1].split("@")[0].partition(":")[2]
            if len(db_pw) >= 6:
                secrets_.append(db_pw)
            leaks = []
            for p in ("/dashboard", "/sales/new", "/rentals/new", "/admin/master?main_tab=mfa", "/admin/system/health",
                      f"/devices/{{TAG}}", "/stock"):
                body = (await c.get(p)).text
                leaks += [p for s_ in secrets_ if s_ and s_ in body]
            out["leaks"] = leaks
            app.dependency_overrides.clear()
            codes = [(await c.get("/iqc/api/health", headers={{"X-OxyQC-Key": "wrong-" + str(i)}})).status_code for i in range(11)]
            out["key_throttle"] = codes
    finally:
        from routers import iqc_api
        iqc_api._key_fails.clear()
        async with AsyncSessionLocal() as db:
            await db.execute(text("delete from tickets where ticket_id = :t"), {{"t": TID}})
            ids = "(select id from devices where barcode = :b)"
            for t in ("stage_movements", "device_location_logs", "device_costing", "iqc_snapshots"):
                await db.execute(text(f"delete from {{t}} where device_id in {{ids}}"), {{"b": TAG}})
            await db.execute(text("delete from devices where barcode = :b"), {{"b": TAG}})
            await db.commit()

asyncio.run(main())
print("RESULT" + json.dumps(out))
"""], capture_output=True, text=True, cwd=ROOT, timeout=600)
    line = [l for l in r.stdout.splitlines() if l.startswith("RESULT")]
    assert line, r.stderr[-3000:]
    o = json.loads(line[-1][6:])
    assert o["ticket_other"] == 404 and o["ticket_owner"] == 200, o          # B2
    if "low_admin_action" in o:
        assert o["low_admin_action"] in (302, 303, 403), o                   # B2
    assert o["xss"][0] == 200 and o["xss"][1] is False and o["xss"][2] is True, o   # B5
    assert o["leaks"] == [], o                                               # B7
    assert o["key_throttle"][:10] == [401] * 10 and o["key_throttle"][10] == 429, o  # B6
