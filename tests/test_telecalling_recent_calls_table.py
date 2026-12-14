"""Telecalling Recent Calls (2026-12-14, Pankaj): the dealer Call History
fields, as a Global Table, with Edit opening the same call pop-up."""
import uuid

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.test_team_productivity_reassigned_attendance import _run, ROOT


def test_recent_calls_table_matches_call_history_and_edits_in_popup(app_client, make_user):  # noqa: F811
    sfx = uuid.uuid4().hex[:6].upper()
    ids = _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
import models  # noqa
from database import AsyncSessionLocal
from models.dealers import Dealer, DealerCall
from utils.timezone import app_now
async def main():
    async with AsyncSessionLocal() as db:
        d = Dealer(dealer_code="ITC{sfx}", business_name="ITest Call Dealer {sfx}", phone="9000{sfx[:6]}")
        db.add(d); await db.flush()
        c = DealerCall(dealer_id=d.id, called_by="t", call_date=app_now(), call_mode="phone", call_type="outbound",
                       call_outcome="interested", items_discussed="ITest Products {sfx}", qty=7, monthly_quantity=20,
                       calling_remark="ITest custom {sfx}", notes="ITest remark {sfx}")
        db.add(c); await db.commit()
        print(d.id, c.id)
asyncio.run(main())
""").strip().splitlines()[-1].split()
    try:
        u, p = make_user("admin")
        _login(app_client, u, p)
        html = app_client.get("/telecalling").text
        assert 'class="gtable2" id="tcRecentTbl"' in html
        for h in ("Products Discussed", "Required Qty", "Monthly Qty", "Ready / Lot", "Custom Requirements", "Remarks"):
            assert f"<th>{h}</th>" in html or f'>{h}</th>' in html, h
        assert f"ITest Products {sfx}" in html and f"ITest custom {sfx}" in html
        assert f'href="/dealers/{ids[0]}/calls/{ids[1]}/edit" data-call-modal' in html
        assert 'id="callLogModal"' in html
        r = app_client.get(f"/dealers/{ids[0]}/calls/{ids[1]}/edit?modal=1")
        assert r.status_code == 200 and "dealer-call-form" in r.text and "<html" not in r.text.lower()[:200]
    finally:
        _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        await db.execute(text("delete from dealer_calls where dealer_id in (select id from dealers where dealer_code='ITC{sfx}')"))
        await db.execute(text("delete from dealers where dealer_code='ITC{sfx}'"))
        await db.commit()
asyncio.run(main())
""")
