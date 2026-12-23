"""Call Log Performance card (2026-12-23) on /telecalling and /telesales-dashboard."""
import json
import re
import uuid

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.test_parts_crate_rows import ROOT, _run, _sql


def _card(html):
    """{username: [calls, count per outcome …]} from the card's chart data."""
    m = re.search(r'id="clpData">(.*?)</script>', html, re.S)
    return {r["username"]: [r["total"], *r["counts"].values()] for r in json.loads(m.group(1))["rows"]} if m else {}


def test_card_scope_split_and_filters(app_client, make_user):  # noqa: F811
    code = "ITCP" + uuid.uuid4().hex[:6].upper()
    admin, apw = make_user("admin")
    boss, bpw = make_user("inventory_manager")
    lead, _ = make_user("telecaller")
    caller, cpw = make_user("telecaller")
    other, _ = make_user("telecaller")
    try:
        _sql(f"update users set reports_to = '{boss}' where username = '{lead}'")
        _sql(f"update users set reports_to = '{lead}' where username = '{caller}'")
        _run(f"""
import asyncio, sys, uuid
sys.path.insert(0, r"{ROOT}")
from datetime import timedelta
from database import AsyncSessionLocal
from models.dealers import Dealer, DealerCall
from utils.timezone import app_now
async def main():
    async with AsyncSessionLocal() as db:
        d = Dealer(id=uuid.uuid4(), dealer_code="{code}", business_name="{code}", contact_person="T", phone="9000000000")
        db.add(d); await db.flush()
        for who, oc, ago in (("{caller}", "details sent", 0), ("{caller}", "Interested", 0), ("{caller}", "no_answer", 0), ("{caller}", "not connected", 0),
                             ("{lead}", "not_interested", 1), ("{other}", "callback", 0)):
            db.add(DealerCall(dealer_id=d.id, call_date=app_now() - timedelta(days=ago), called_by=who, call_outcome=oc))
        await db.commit()
asyncio.run(main())
""")
        _login(app_client, boss, bpw)
        page = app_client.get("/telecalling").text
        got = _card(page)
        assert set(got) == {caller, lead}                       # the team, not `other`
        assert got[caller][0] == 4 and sorted(got[caller][1:]) == [1, 1, 2]    # both spellings of Not Connected together
        assert got[lead][0] == 0                                # called yesterday, not today
        assert _sql(f"select full_name from users where username = '{lead}'") in page
        one = app_client.get(f"/telecalling?assigned={caller}").text
        assert set(_card(one)) == {caller}
        # the Interested column's link lists only Interested, not Detail Sent too
        m = re.search(r'id="tcRecentTbl".*?<tbody>(.*?)</tbody>',
                      app_client.get(f"/telecalling?assigned={caller}&outcome=interested_only").text, re.S)
        assert m.group(1).count("<tr>") == 1

        app_client.cookies.clear()
        _login(app_client, caller, cpw)
        assert "Call Log Performance" not in app_client.get("/telecalling").text      # no team: no card

        app_client.cookies.clear()
        _login(app_client, admin, apw)
        assert {caller, other} <= set(_card(app_client.get("/telecalling").text))
        dash = app_client.get("/telesales-dashboard").text
        assert {caller, lead, other} <= set(_card(dash))
        # accounts with the same full name count as one Sales Account Manager: give each its own
        _sql(f"update users set full_name = username where username in ('{boss}', '{lead}', '{caller}', '{other}')")
        _sql(f"update users set role = 'sales_account_manager' where username = '{boss}'")
        assert set(_card(app_client.get(f"/telesales-dashboard?sam={boss}").text)) == {caller, lead}
    finally:
        _sql(f"delete from dealer_calls where dealer_id in (select id from dealers where dealer_code = '{code}')")
        _sql(f"delete from dealers where dealer_code = '{code}'")
