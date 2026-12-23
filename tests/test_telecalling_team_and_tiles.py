"""/telecalling (2026-12-23): a manager sees everyone below them in Report To; each tile lists what it counts."""
import re
import uuid

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.test_parts_crate_rows import ROOT, _run, _sql


def _rows(html):
    m = re.search(r'id="tcRecentTbl".*?<tbody>(.*?)</tbody>', html, re.S)
    return m.group(1).count("<tr>") if m else 0


def _tile(html, label):
    m = re.search(r'<div class="oxt-count" >\s*([\d,]+)</div><div class="oxt-label" >' + label + "</div>", html)
    return int(m.group(1))


def test_team_and_tiles(app_client, make_user):  # noqa: F811
    x = uuid.uuid4().hex[:6]
    boss, pw = make_user("inventory_manager")            # any role without "see everyone"
    lead, _ = make_user("telecaller")
    caller, cpw = make_user("telecaller")
    other, _ = make_user("telecaller")
    code = "ITTC" + x.upper()
    try:
        _sql(f"update users set reports_to = '{boss}' where username = '{lead}'")
        _sql(f"update users set reports_to = '{lead}' where username = '{caller}'")
        _run(f"""
import asyncio, sys, uuid
sys.path.insert(0, r"{ROOT}")
from database import AsyncSessionLocal
from models.dealers import Dealer, DealerCall
from utils.timezone import app_now
async def main():
    async with AsyncSessionLocal() as db:
        d = Dealer(id=uuid.uuid4(), dealer_code="{code}", business_name="{code}", contact_person="T", phone="9000000000")
        db.add(d); await db.flush()
        for who, oc in (("{caller}", "details sent"), ("{caller}", "Interested"), ("{caller}", "no_answer"), ("{lead}", "not_interested"), ("{other}", "details_sent")):
            db.add(DealerCall(dealer_id=d.id, call_date=app_now(), called_by=who, call_outcome=oc))
        await db.commit()
asyncio.run(main())
""")
        _login(app_client, boss, pw)
        get = lambda qs="": app_client.get(f"/telecalling?q={code}{qs}").text
        page = get()
        assert _rows(page) == 4 and _tile(page, "Total Calls") == 4       # not `other`
        assert f'value="{caller}"' in page and f'value="{other}"' not in page
        assert _rows(get(f"&assigned={other}")) == 0                       # can't be typed into the URL
        for label, key, n in (("Interested", "interested", 2), ("Not Interested", "not_interested", 1),
                              ("Not Connected", "not_connected", 1), ("Connected", "connected", 1)):
            p = get(f"&outcome={key}")
            assert _tile(p, label) == n == _rows(p), label
            assert _tile(p, "Total Calls") == 4                            # other tiles keep their numbers
        app_client.cookies.clear()
        _login(app_client, caller, cpw)
        assert _rows(get()) == 3                                           # a caller: own calls only
        assert _rows(get(f"&assigned={lead}")) == 0
    finally:
        _sql(f"delete from dealer_calls where dealer_id in (select id from dealers where dealer_code = '{code}')")
        _sql(f"delete from dealers where dealer_code = '{code}'")
