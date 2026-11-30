"""Security alerts to admins (Data Security Checklist E9, 2026-11-29): an alert
reaches every active admin's bell once, and the same alert within the hour is
not repeated. Runs in its own process against the local database."""
import json
import pathlib
import subprocess
import sys

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)


def test_alert_admins_once_per_hour():
    r = subprocess.run([sys.executable, "-c", f"""
import asyncio, json, sys, uuid
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import select, func, text
from database import AsyncSessionLocal
from models.notification import Notification
from models.user import User, UserRole
from services.security_alerts import alert_admins

KEY = "zztest-" + uuid.uuid4().hex[:6]
TITLE = "ZZ test alert " + KEY
async def main():
    async with AsyncSessionLocal() as db:
        admins = (await db.execute(select(func.count()).select_from(User).where(User.role == UserRole.admin, User.status == True))).scalar()
        first = await alert_admins(db, KEY, TITLE, "test")
        second = await alert_admins(db, KEY, TITLE, "test")
        n = (await db.execute(select(func.count()).select_from(Notification).where(Notification.title == TITLE))).scalar()
        await db.execute(text("delete from notifications where title = :t"), {{"t": TITLE}})
        await db.execute(text("delete from app_settings where key = :k"), {{"k": "secalert:" + KEY}})
        await db.commit()
    print("RESULT" + json.dumps({{"admins": admins, "first": first, "second": second, "rows": n}}))
asyncio.run(main())
"""], capture_output=True, text=True, cwd=ROOT, timeout=300)
    line = [l for l in r.stdout.splitlines() if l.startswith("RESULT")]
    assert line, r.stderr[-3000:]
    o = json.loads(line[-1][6:])
    assert o["first"] is True and o["second"] is False, o
    assert o["rows"] == o["admins"], o
