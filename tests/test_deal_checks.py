"""Checks between deal stages (2026-12-25, Pankaj): approvals before Next Stage,
quote + PO / SO before WON, supplier KYC, own work, full payment, quote lock,
margin 5% -> Level 2, closing date + OEM."""
import asyncio
import json
import pathlib
import subprocess
import sys
import uuid
from urllib.parse import unquote_plus

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)
HEAD = f"""
import asyncio, sys, uuid, json
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import select, delete, update
from database import AsyncSessionLocal
from models.crm import *
from models.crm import CRMSourcingDeal, CRMSourcingStep, CRMSalesOpportunity, CRMSalesStep, CRMQuote, CRMQuoteItem, CRMContact, CRMPurchaseOrder, CRMSalesOrder, SupplierPayment, CustomerReceipt, CRMActivity
U = uuid.UUID
"""


def _run(body):
    src = HEAD + "async def main():\n    async with AsyncSessionLocal() as db:\n" + "\n".join("        " + l for l in body.strip().splitlines()) + "\nasyncio.run(main())\n"
    r = subprocess.run([sys.executable, "-c", src], capture_output=True, text=True, cwd=ROOT, timeout=120)
    assert r.returncode == 0, r.stderr[-2500:]
    return r.stdout.strip()


class Web:
    """One person's browser: signs in once, keeps the cookies."""
    def __init__(self, client, user, pw):
        self.c, self.u = client, user
        client.cookies.clear()
        _login(client, user, pw)
        self.jar = dict(client.cookies)

    def _me(self):
        self.c.cookies.clear()
        for k, v in self.jar.items():
            self.c.cookies.set(k, v)

    def post(self, url, **data):
        self._me()
        csrf = self.jar.get("csrf_token", "")
        r = self.c.post(url, data={"csrf_token": csrf, **data}, headers={"x-csrf-token": csrf}, follow_redirects=False)
        assert r.status_code in (302, 303), (r.status_code, r.text[:300])
        return unquote_plus(r.headers["location"])

    def get(self, url):
        self._me()
        r = self.c.get(url)
        assert r.status_code == 200, (url, r.status_code)
        return r.text


def _deal(kind, did):
    M = "CRMSourcingDeal" if kind == "supplier" else "CRMSalesOpportunity"
    return json.loads(_run(f"d=(await db.execute(select({M}).where({M}.id==U('{did}')))).scalar_one()\nprint(json.dumps(dict(stage=d.stage,outcome=d.outcome,oem=d.oem)))"))


def test_deal_checks(app_client, make_user):  # noqa: F811
    sfx = uuid.uuid4().hex[:6].upper()
    boss = Web(app_client, *make_user("admin"))      # approver
    maker = Web(app_client, *make_user("admin"))     # creates the deals
    cid = _run(f"c=CRMContact(id=uuid.uuid4(),company_name='DC {sfx}',contact_code='DC{sfx}')\ndb.add(c)\nawait db.commit()\nprint(c.id)")
    ids = {}
    try:
        # 9. closing date and OEM
        loc = maker.post("/crm/sourcing/new", title=f"T {sfx}", contact_id=cid)
        assert "Fill in Expected Close Date and OEM" in loc
        assert "Fill in OEM" in maker.post("/crm/sales/new", title=f"T {sfx}", contact_id=cid, expected_close_date="2027-02-01")

        # ── Supplier Deal, margin 2% -> Level 2 mandatory
        loc = maker.post("/crm/sourcing/new", title=f"T {sfx}", contact_id=cid, expected_close_date="2027-02-01", oem="Dell",
                         est_quantity="10", asking_price_unit="1000", our_offer_unit="980")
        sd = ids["supplier"] = loc.split("/crm/sourcing/")[1].split("?")[0]
        S = f"/crm/sourcing/{sd}"
        boss_step = lambda k, **kw: boss.post(f"{S}/steps/{k}/decide", decision="approved", **kw)   # noqa: E731
        assert "won" not in _deal("supplier", sd)["stage"]
        loc = maker.post(S + "/stage", new_stage="won")                                   # 2. no quote, no PO
        assert "No Purchase Order" in loc and "Quote Level 1" in loc and _deal("supplier", sd)["outcome"] is None
        assert "skipped" in maker.post(S + "/stage", new_stage="quote")                   # a direct move can't jump stages
        for _ in range(2):
            maker.post(S + "/next-stage")
        assert _deal("supplier", sd)["stage"] == "pricing_approval"
        assert "approver is not assigned" in maker.post(S + "/next-stage")                # 1.
        assert "created this deal" in maker.post(S + "/steps/pricing_l1/assign", username=maker.u)   # 4.
        maker.post(S + "/steps/pricing_l1/assign", username=boss.u)
        assert "is pending" in maker.post(S + "/next-stage")
        assert "created this deal" in maker.post(S + "/steps/pricing_l1/decide", decision="approved")
        boss_step("pricing_l1")
        assert "Moved to Quote" in maker.post(S + "/next-stage")
        for k in ("quote_l1", "quote_l2"):
            maker.post(f"{S}/steps/{k}/assign", username=boss.u)
        assert "KYC of" in boss_step("quote_l1")                                          # 3.
        assert "approved" in boss_step("quote_l1", note="old supplier, papers on the way")   # admin with a reason
        page = maker.get(S)
        assert "margin is below 5%" in page and "Before Next Stage" in page               # 7.
        assert "Level 2 approval is pending" in maker.post(S + "/next-stage")
        _run(f"await db.execute(update(CRMContact).where(CRMContact.id==U('{cid}')).values(kyc_verified=True))\nawait db.commit()")
        assert "approved" in boss_step("quote_l2")
        assert "Moved to Negotiations" in maker.post(S + "/next-stage")
        assert "Mark WON" in maker.get(S)
        loc = maker.post(S + "/stage", new_stage="won")
        assert "No Purchase Order" in loc and "Negotiations Level 1" in loc
        assert "Mark the deal WON" in maker.post(S + "/stage", new_stage="received") or _deal("supplier", sd)["stage"] == "negotiation"
        maker.post(S + "/steps/negotiation_l1/assign", username=boss.u)
        boss_step("negotiation_l1")
        maker.post(S + "/next-stage")
        _run(f"db.add(CRMPurchaseOrder(id=uuid.uuid4(),po_number='PO-DC{sfx}',deal_id=U('{sd}'),contact_id=U('{cid}'),total_amount=9800,created_by='x'))\nawait db.flush()\npo=(await db.execute(select(CRMPurchaseOrder).where(CRMPurchaseOrder.po_number=='PO-DC{sfx}'))).scalar_one()\nfrom models.crm import CRMPOLineItem\ndb.add(CRMPOLineItem(po_id=po.id,item_name='Laptop',description='',quantity=10,unit_price=980,total_price=9800))\nawait db.commit()")
        maker.post(S + "/steps/po_l1/assign", username=boss.u)
        boss_step("po_l1")
        assert "marked WON" in maker.post(S + "/stage", new_stage="won")
        assert _deal("supplier", sd)["stage"] == "payment"
        # 5. part payment, then the rest
        maker.post(S + "/steps/payment_l1/assign", username=boss.u)
        assert "Accounts page" in boss_step("payment_l1")
        pay = lambda amt: boss.post(f"/accounts/deal-payment/supplier/{sd}/verify", utr_number="U1", payment_date="2026-12-25",   # noqa: E731
                                    payment_amount=str(amt), payment_mode="neft")
        assert "balance ₹5,800.00" in pay(4000)
        assert _deal("supplier", sd)["stage"] == "payment"
        assert "Payment is not complete" in maker.post(S + "/next-stage") and "Balance:" in maker.get(S)
        assert "4,000" in boss.get("/accounts/supplier-payments")
        assert "Payment stage Done" in pay(5800)
        assert _deal("supplier", sd)["stage"] == "received"
        # 8. GRN against the PO
        assert f"No GRN is made for PO-DC{sfx}" in maker.post(S + "/close")
        assert f"PO-DC{sfx}" in maker.get("/grn/po-options")
        loc = maker.post("/grn/create-manual", source="invoice", po_number=f"po-dc{sfx.lower()}", quantity="8", physical_quantity="8", sender_name=f"DC {sfx}")
        assert f"linked to PO-DC{sfx}: received 8 of 10 (2 short)" in loc
        assert "received 8 of 10, 2 short" in maker.get(S) and "Enter a reason" in maker.post(S + "/close")
        assert "closed" in maker.post(S + "/close", reason="2 damaged, returned to supplier") and _deal("supplier", sd)["stage"] == "closed"

        # ── 5% margin: Level 1 mandatory, Level 2 Not Required
        s5 = maker.post("/crm/sourcing/new", title=f"T {sfx}", contact_id=cid, expected_close_date="2027-02-01", oem="Dell",
                        est_quantity="10", asking_price_unit="1000", our_offer_unit="950").split("/crm/sourcing/")[1].split("?")[0]
        F = f"/crm/sourcing/{s5}"
        _run(f"await db.execute(update(CRMSourcingDeal).where(CRMSourcingDeal.id==U('{s5}')).values(stage='quote'))\nawait db.commit()")
        assert "Not Required" in maker.get(F)
        assert "Not Required" in maker.post(F + "/steps/quote_l2/assign", username=boss.u)
        assert "Quote Level 1" in maker.post(F + "/next-stage")
        maker.post(F + "/steps/quote_l1/assign", username=boss.u)
        boss.post(F + "/steps/quote_l1/decide", decision="approved")
        assert "Moved to Negotiations" in maker.post(F + "/next-stage")
        _run(f"await db.execute(delete(CRMSourcingStep).where(CRMSourcingStep.deal_id==U('{s5}')))\nawait db.execute(delete(CRMActivity).where(CRMActivity.deal_id==U('{s5}')))\nawait db.commit()")

        # ── Customer Deal: cost not known -> Level 2; then the quote lock
        loc = maker.post("/crm/sales/new", title=f"T {sfx}", contact_id=cid, expected_close_date="2027-02-01", oem="Mixed", required_qty="2", budget_per_unit="500")
        so = ids["customer"] = loc.split("/crm/sales/")[1].split("?")[0]
        O = f"/crm/sales/{so}"
        qid = _run(f"q=CRMQuote(id=uuid.uuid4(),quote_number='QT-DC{sfx}',contact_id=U('{cid}'),opportunity_id=U('{so}'),total_amount=1000,status='added',created_by='{maker.u}')\ndb.add(q)\nawait db.flush()\ndb.add(CRMQuoteItem(quote_id=q.id,device_type='Dell 5400',quantity=2,unit_price=500,total_price=1000))\nd=(await db.execute(select(CRMSalesOpportunity).where(CRMSalesOpportunity.id==U('{so}')))).scalar_one()\nd.quote_id=q.id\nd.stage='quote'\nawait db.commit()\nprint(q.id)")
        assert "through the Quote approvals" in boss.post(f"/crm/quotes/{qid}/status", new_status="approved")
        for k in ("quote_l1", "quote_l2"):
            maker.post(f"{O}/steps/{k}/assign", username=boss.u)
        assert "Sales Order" not in boss.post(f"{O}/steps/quote_l1/decide", decision="approved")
        assert "margin is not known" in maker.get(O)
        # Our Cost: 960 of 1,000 = 4% -> Level 2; 950 = 5% -> Not Required
        maker.post(O + "/pricing", required_qty="2", budget_per_unit="500", cost_total="960")
        assert "margin is below 5%" in maker.get(O)
        maker.post(O + "/pricing", required_qty="2", budget_per_unit="500", cost_total="950")
        assert "Not Required" in maker.get(O)
        maker.post(O + "/pricing", required_qty="2", budget_per_unit="500", cost_total="960")
        assert "Sales Order" in boss.post(f"{O}/steps/quote_l2/decide", decision="approved")
        assert "cannot be edited" in maker.post(f"/crm/quotes/{qid}/edit", device_type="x", quantity="1", unit_price="1")   # 6.
        assert "Enter a reason" in maker.post(f"/crm/quotes/{qid}/status", new_status="negotiation")
        assert "Reason to reopen" in maker.get(f"/crm/quotes/{qid}")
        assert "Status updated" in maker.post(f"/crm/quotes/{qid}/status", new_status="negotiation", reason="price change")
        assert "Quote Level 1 approval is pending" in maker.post(O + "/stage", new_stage="won")
        # admin goes ahead with a reason, kept in the Activity Log
        assert "marked WON" in maker.post(O + "/stage", new_stage="won", override_reason="customer paid advance")
        assert "customer paid advance" in maker.get(O)
    finally:
        _run(f"""
for M, S, i in ((CRMSourcingDeal, CRMSourcingStep, '{ids.get('supplier', uuid.uuid4())}'), (CRMSalesOpportunity, CRMSalesStep, '{ids.get('customer', uuid.uuid4())}')):
    await db.execute(delete(S).where(S.deal_id == U(i)))
    await db.execute(delete(CRMActivity).where(CRMActivity.deal_id == U(i)))
await db.execute(delete(SupplierPayment).where(SupplierPayment.contact_id == U('{cid}')))
from models.grn_import import GRNImport
from models.crm import CRMPOLineItem
await db.execute(delete(GRNImport).where(GRNImport.sender_name == 'DC {sfx}'))
await db.execute(delete(CRMPOLineItem).where(CRMPOLineItem.po_id.in_(select(CRMPurchaseOrder.id).where(CRMPurchaseOrder.contact_id == U('{cid}')))))
await db.execute(delete(CRMPurchaseOrder).where(CRMPurchaseOrder.contact_id == U('{cid}')))
sos = (await db.execute(select(CRMSalesOrder).where(CRMSalesOrder.contact_id == U('{cid}')))).scalars().all()
from sqlalchemy.orm import selectinload
for so in (await db.execute(select(CRMSalesOrder).options(selectinload(CRMSalesOrder.items)).where(CRMSalesOrder.contact_id == U('{cid}')))).scalars().all():
    await db.delete(so)
await db.flush()
await db.execute(update(CRMSalesOpportunity).where(CRMSalesOpportunity.contact_id == U('{cid}')).values(quote_id=None))
qs = select(CRMQuote.id).where(CRMQuote.contact_id == U('{cid}'))
await db.execute(delete(CRMQuoteItem).where(CRMQuoteItem.quote_id.in_(qs)))
await db.execute(delete(CRMQuote).where(CRMQuote.contact_id == U('{cid}')))
await db.execute(delete(CRMSourcingDeal).where(CRMSourcingDeal.contact_id == U('{cid}')))
await db.execute(delete(CRMSalesOpportunity).where(CRMSalesOpportunity.contact_id == U('{cid}')))
await db.execute(delete(CRMActivity).where(CRMActivity.contact_id == U('{cid}')))
await db.execute(delete(CRMContact).where(CRMContact.id == U('{cid}')))
await db.commit()
""")


def test_margin_rule():
    """Supplier margin from the Pricing card; 5% is enough for Level 1 only."""
    from types import SimpleNamespace as N
    from services import deal_checks as dc
    m = lambda a, o: asyncio.run(dc.margin_pct(None, "supplier", N(asking_price_total=a, our_offer_total=o)))   # noqa: E731
    assert m(1000, 950) == 5.0 and m(1000, 951) < 5 and m(1000, None) is None and m(0, 10) is None
    need = lambda a, o: asyncio.run(dc.level2_needed(None, "supplier", N(asking_price_total=a, our_offer_total=o)))   # noqa: E731
    assert [need(1000, 950), need(1000, 951), need(1000, None)] == [False, True, True]
