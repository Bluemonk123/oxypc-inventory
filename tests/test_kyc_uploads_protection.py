"""KYC / uploaded files (2026-11-29, Data Security Checklist A3 / A6, DPDP):
- /uploads needs a staff login (partners only for /uploads/partner/photos/),
  and files are sent with Cache-Control: private, no-store;
- KYC uploads accept only PDF / images up to 10 MB;
- Aadhaar numbers are shown masked, and an unchanged masked value keeps the
  stored number. Runs in its own process against the local database."""
import json
import pathlib
import subprocess
import sys

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)


def test_mask_aadhaar():
    from utils.masking import mask_aadhaar, is_masked
    assert mask_aadhaar("1234 5678 9012") == "XXXX-XXXX-9012"
    assert mask_aadhaar("123456789012") == "XXXX-XXXX-9012"
    assert mask_aadhaar("ABCDE1234F") == "ABCDE1234F"        # PAN unchanged
    assert mask_aadhaar(None) == ""
    assert is_masked("xxxx-xxxx-9012") and not is_masked("123456789012")


def test_uploads_need_login_and_kyc_limits():
    r = subprocess.run([sys.executable, "-c", f"""
import asyncio, json, os, sys, uuid
from urllib.parse import unquote_plus
sys.path.insert(0, r"{ROOT}")
from httpx import AsyncClient, ASGITransport
from sqlalchemy import select, text
from main import app
from database import AsyncSessionLocal
from models.user import User, UserRole
from models.crm import CRMContact
from auth.dependencies import create_access_token

out = {{}}
NAME = "zz_" + uuid.uuid4().hex + ".pdf"
PHOTO = "zz_" + uuid.uuid4().hex + ".jpg"
crm_dir = os.path.join(r"{ROOT}", "uploads", "crm"); os.makedirs(crm_dir, exist_ok=True)
ph_dir = os.path.join(r"{ROOT}", "uploads", "partner", "photos"); os.makedirs(ph_dir, exist_ok=True)
open(os.path.join(crm_dir, NAME), "wb").write(b"%PDF-1.4 test")
open(os.path.join(ph_dir, PHOTO), "wb").write(b"jpgdata")
CODE = None
async def main():
    global CODE
    async with AsyncSessionLocal() as db:
        admin = (await db.execute(select(User).where(User.role == UserRole.admin, User.status == True))).scalars().first()
    tok = create_access_token({{"sub": admin.username, "role": "admin"}})
    T = ASGITransport(app=app)
    async with AsyncClient(transport=T, base_url="http://t") as c:
        r = await c.get(f"/uploads/crm/{{NAME}}")
        out["anon_file"] = r.status_code
        r = await c.get(f"/uploads/crm/{{NAME}}", headers={{"accept": "text/html"}})
        out["anon_page_link"] = (r.status_code, r.headers.get("location"))
        out["anon_photo"] = (await c.get(f"/uploads/partner/photos/{{PHOTO}}")).status_code
        c.cookies.set("partner_token", "not-a-real-token")
        out["fake_partner"] = (await c.get(f"/uploads/partner/photos/{{PHOTO}}")).status_code
    async with AsyncClient(transport=T, base_url="http://t") as c:
        c.cookies.set("access_token", tok); c.cookies.set("csrf_token", "t")
        r = await c.get(f"/uploads/crm/{{NAME}}")
        out["staff_file"] = (r.status_code, r.headers.get("cache-control"), r.content[:8].decode())
        out["staff_missing"] = (await c.get("/uploads/crm/nope_" + NAME)).status_code
        out["traversal"] = (await c.get("/uploads/../.env")).status_code
        # KYC upload limits on a new account
        base = {{"csrf_token": "t", "contact_type": "buyer", "company_name": "ZZ KYC " + NAME[:8], "status": "active"}}
        r = await c.post("/crm/contacts/new", data=base, files={{"pan_doc": ("pan.exe", b"MZ", "application/octet-stream")}},
                         headers={{"X-CSRF-Token": "t"}})
        # .exe is refused by the upload guard before the route (utils/upload_guard.py, 2026-12-05)
        out["bad_type"] = (r.status_code, "pan.exe" in unquote_plus(r.headers.get("location") or "") + r.text)
        big = b"0" * (10 * 1024 * 1024 + 10)
        r = await c.post("/crm/contacts/new", data=base, files={{"pan_doc": ("pan.pdf", big, "application/pdf")}},
                         headers={{"X-CSRF-Token": "t"}})
        out["too_big"] = (r.status_code, "larger" in unquote_plus(r.headers.get("location") or ""))
    async with AsyncSessionLocal() as db:
        out["nothing_saved"] = (await db.execute(text("select count(*) from crm_contacts where company_name = :n"),
                                                 {{"n": base["company_name"]}})).scalar()
try:
    asyncio.run(main())
finally:
    for f in (os.path.join(crm_dir, NAME), os.path.join(ph_dir, PHOTO)):
        if os.path.exists(f): os.remove(f)
print("RESULT" + json.dumps(out))
"""], capture_output=True, text=True, cwd=ROOT, timeout=600)
    line = [l for l in r.stdout.splitlines() if l.startswith("RESULT")]
    assert line, r.stderr[-3000:]
    o = json.loads(line[-1][6:])
    assert o["anon_file"] == 401, o
    assert o["anon_page_link"] == [302, "/auth/login"], o
    assert o["anon_photo"] == 401 and o["fake_partner"] == 401, o
    assert o["staff_file"][0] == 200 and o["staff_file"][1] == "private, no-store" and o["staff_file"][2].startswith("%PDF"), o
    assert o["staff_missing"] == 404 and o["traversal"] in (400, 404), o
    assert o["bad_type"][0] in (303, 400) and o["bad_type"][1] and o["too_big"] == [302, True], o
    assert o["nothing_saved"] == 0, o
