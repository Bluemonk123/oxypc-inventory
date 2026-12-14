"""Telecaller Lead -> Delete (2026-12-14, Pankaj): permanently deletes the
ticked leads with their quotations and quotation lines, audit first. Admin
only by default; a role without the Delete tick gets no button and a 403."""
import uuid

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.test_team_productivity_reassigned_attendance import _run, ROOT


def _seed(sfx):
    return _run(f"""
import asyncio, sys, uuid
sys.path.insert(0, r"{ROOT}")
import models  # noqa
from database import AsyncSessionLocal
from models.dealers import Dealer
from models.dealer_lead import DealerLead
from models.dealer_quotation import DealerQuotation, DealerQuotationItem
async def main():
    async with AsyncSessionLocal() as db:
        d = Dealer(dealer_code="ITD{sfx}", business_name="ITest Lead Dealer {sfx}")
        db.add(d); await db.flush()
        lead = DealerLead(lead_number="LD-IT-{sfx}", dealer_id=d.id, created_by="t")
        db.add(lead); await db.flush()
        q = DealerQuotation(quote_number="QT-IT-{sfx}", dealer_id=d.id, customer_name="X", lead_id=lead.id,
                            total_quantity=1, total_price=1000)
        db.add(q); await db.flush()
        db.add(DealerQuotationItem(quotation_id=q.id, product_name="Laptop", quantity=1, unit_price=1000, total_price=1000))
        await db.commit()
        print(lead.id)
asyncio.run(main())
""").strip().splitlines()[-1]


def _counts(sfx):
    return _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        a = (await db.execute(text("select count(*) from dealer_leads where lead_number='LD-IT-{sfx}'"))).scalar()
        b = (await db.execute(text("select count(*) from dealer_quotations where quote_number='QT-IT-{sfx}'"))).scalar()
        c = (await db.execute(text("select count(*) from audit_logs where action='TELECALLER_LEAD_DELETED' "
                                   "and old_value::text like '%LD-IT-{sfx}%'"))).scalar()
        print(a, b, c)
asyncio.run(main())
""").strip().splitlines()[-1]


def _cleanup(sfx):
    _run(f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        await db.execute(text("delete from dealer_quotation_items where quotation_id in (select id from dealer_quotations where quote_number='QT-IT-{sfx}')"))
        await db.execute(text("delete from dealer_quotations where quote_number='QT-IT-{sfx}'"))
        await db.execute(text("delete from dealer_leads where lead_number='LD-IT-{sfx}'"))
        await db.execute(text("delete from dealers where dealer_code='ITD{sfx}'"))
        await db.commit()
asyncio.run(main())
""")


def test_admin_deletes_lead_with_quotations_and_audit(app_client, make_user):  # noqa: F811
    sfx = uuid.uuid4().hex[:6].upper()
    lead_id = _seed(sfx)
    try:
        u, p = make_user("admin")
        _login(app_client, u, p)
        html = app_client.get("/telecaller-leads").text
        assert 'id="tlDelBtn"' in html and f'value="{lead_id}"' in html
        csrf = app_client.cookies.get("csrf_token") or "x"
        r = app_client.post("/telecaller-leads/delete", data={"csrf_token": csrf, "lead_ids": lead_id},
                            headers={"X-CSRF-Token": csrf}, follow_redirects=False)
        assert r.status_code == 302 and "success" in r.headers["location"], r.headers.get("location")
        assert _counts(sfx) == "0 0 1"
    finally:
        _cleanup(sfx)


def test_role_without_delete_tick_cannot_delete(app_client, make_user):  # noqa: F811
    sfx = uuid.uuid4().hex[:6].upper()
    lead_id = _seed(sfx)
    try:
        from models.role_permissions import has_perm
        u, p = make_user("sales")
        _login(app_client, u, p)
        assert not has_perm("sales", "telecaller_leads", "delete")
        csrf = app_client.cookies.get("csrf_token") or "x"
        r = app_client.post("/telecaller-leads/delete", data={"csrf_token": csrf, "lead_ids": lead_id},
                            headers={"X-CSRF-Token": csrf}, follow_redirects=False)
        assert r.status_code in (302, 303, 403) and "success" not in (r.headers.get("location") or "")
        assert _counts(sfx).startswith("1 1")
    finally:
        _cleanup(sfx)
