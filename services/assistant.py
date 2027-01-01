"""OxyPC Assistant (2026-12-08, Pankaj) — the help chatbot on every page.

Works fully inside the app (no outside service): a sentence is read with
word lists, synonyms, close-spelling matches and number / date patterns, then
answered from the database.

  ask(text | structured)  ->  a reply with up to 5 recent items per card
  open(ref)               ->  one record: key facts, files, related items (deeper)
  export(cat, filters)    ->  CSV rows for "export ..." questions

Every category checks the user's Permission Matrix (module "enable"; exports
need "export"), so the assistant never shows what the user's pages wouldn't.
Read-only: nothing here changes data.
"""
import contextvars
import difflib
import re
import uuid
from datetime import date, datetime, timedelta

from sqlalchemy import Integer, String, and_, case, func, literal_column, or_, select

from utils.sales_person import real_sale
from utils.timezone import app_now

PAGE = 5

# Who's records this request may see (2026-12-08, Pankaj): admin → everyone; a Group Config
# manager → their team (every level down) + themselves; anyone else → only their own.
# Shared lists (tags, lots, GRN, parts, stage history …) aren't owned and aren't narrowed.
SCOPED = {"sale", "return", "creditnote", "dealercn", "contact", "dealer", "sdeal", "cdeal", "quote", "dquote", "po", "so",
          "spay", "receipt", "reopen", "partreq", "partsrc", "partsale", "ticket", "rental", "workorder"}
_SCOPE = contextvars.ContextVar("oxa_scope", default=None)
# "sales of Somesh and his team" (2026-12-11, Pankaj): set by assistant_learn.smart_ask for one
# question — {"people": "user1,user2|Full Name", "label": "Somesh Chauhan and team"} or None.
_PEOPLE = contextvars.ContextVar("oxa_people", default=None)
DENY = "You don't have rights to access this information."


async def set_scope(db, user):
    """Call once per request. None = sees everything."""
    if role_of(user) == "admin":
        _SCOPE.set(None)
        return None
    from utils.attendance_groups import is_group_manager, managed_usernames
    names = {user.username}
    try:
        if await is_group_manager(db, user.username):
            names |= set(await managed_usernames(db, user.username))
    except Exception:
        await db.rollback()
    from models.user import User
    rows = (await db.execute(select(User.id, User.full_name).where(User.username.in_(names)))).all()
    sc = {"names": {n.lower() for n in names} | {(fn or "").lower() for _i, fn in rows if fn},
          "uids": {i for i, _fn in rows}, "team": len(names) > 1}
    _SCOPE.set(sc)
    return sc


def _scope_w(key):
    """[clause] limiting list `key` to the current scope, or []."""
    sc = _SCOPE.get()
    c = CATS.get(key)
    if sc is None or c is None or key not in SCOPED:
        return []
    cols = (c.get("fk") or {}).get("user")
    if cols is None:
        return []
    ors = []
    for cc in (cols if isinstance(cols, tuple) else (cols,)):
        try:
            pt = cc.type.python_type
        except NotImplementedError:
            pt = str
        if pt is uuid.UUID:
            if sc["uids"]:
                ors.append(cc.in_(list(sc["uids"])))
        else:
            ors.append(func.lower(func.cast(cc, String)).in_(list(sc["names"])))
    return [or_(*ors)] if ors else [False]


def _scope_model(model):
    for k in SCOPED:
        if k in CATS and CATS[k]["model"] is model and not CATS[k].get("open_as"):
            return _scope_w(k)
    return []


# ───────────────────────── small helpers ─────────────────────────
def role_of(user):
    r = getattr(user, "role", "")
    return getattr(r, "value", None) or str(r)


def _perm(user, mods, action="enable"):
    from models.role_permissions import has_perm
    role = role_of(user)
    if role == "admin":
        return True
    if mods == "admin":
        return False
    return any(has_perm(role, m, action) for m in mods)


def d(v, with_time=False):
    if not v:
        return ""
    if isinstance(v, datetime):
        return v.strftime("%d-%m-%Y %H:%M" if with_time else "%d-%m-%Y")
    if isinstance(v, date):
        return v.strftime("%d-%m-%Y")
    return str(v)


def money(v):
    if v is None or v == "":
        return ""
    try:
        return "₹" + f"{float(v):,.0f}"
    except (TypeError, ValueError):
        return str(v)


def ev(v):
    return getattr(v, "value", v) if v is not None else ""


def stage_label(st):
    from models.device import STAGE_LABELS
    if st is None:
        return ""
    return STAGE_LABELS.get(st, ev(st)) or ""


def nice(s):
    return str(ev(s) or "").replace("_", " ").title()


def _pk(model, raw):
    col = model.__table__.primary_key.columns.values()[0]
    try:
        pt = col.type.python_type
    except NotImplementedError:
        pt = str
    try:
        if pt is int:
            return int(raw)
        if pt is uuid.UUID:
            return uuid.UUID(str(raw))
    except (TypeError, ValueError):
        return None
    return raw


def ref(cat, obj):
    return f"{cat}:{obj.id}"


# ───────────────────────── category registry ─────────────────────────
# Each category: label, icon, words (what users type), mods (Permission Matrix
# modules; any one enabled is enough), model + columns used for search, and
# builders for a list row, the detail view and the CSV export.
CATS = {}


def cat(key, **kw):
    kw["key"] = key
    CATS[key] = kw
    return kw


def _models():
    from models.device import Device, StageMovement
    from models.lot import Lot
    from models.sales import Sale, Return
    from models.dealer_quotation import DealerQuotation
    from models import crm
    from models.dealers import Dealer, DealerCreditNote
    from models.part_request import PartRequest, PartSourcingRequest
    from models.spare_parts import SparePart
    from models.grn_import import GRNImport
    from models.parts_grn import PartsGRN
    from models.part_sales import PartSale
    from models.user import User
    from models.ticket import Ticket
    from models.rental import RentalRecord
    from models.work_order import WorkOrder
    from models.pna_part import DevicePNAPart
    from models.block_tags import BlockRecord, BlockRecordItem
    return dict(WorkOrder=WorkOrder, DevicePNAPart=DevicePNAPart, BlockRecord=BlockRecord, BlockRecordItem=BlockRecordItem, Device=Device, StageMovement=StageMovement, Lot=Lot, Sale=Sale, Return=Return,
                DealerQuotation=DealerQuotation, crm=crm, Dealer=Dealer, DealerCreditNote=DealerCreditNote,
                PartRequest=PartRequest, PartSourcingRequest=PartSourcingRequest, SparePart=SparePart,
                GRNImport=GRNImport, PartsGRN=PartsGRN, PartSale=PartSale, User=User, Ticket=Ticket,
                RentalRecord=RentalRecord)


_BUILT = False


async def _enrich_block(db, rows, items):
    """Block / Hold rows: who blocked, for whom, the Block ID."""
    M = _models()
    BR, User = M["BlockRecord"], M["User"]
    ids = {r.block_record_id for r in rows if r.block_record_id}
    if not ids:
        return
    recs = {b.id: b for b in (await db.execute(select(BR).where(BR.id.in_(ids)))).scalars().all()}
    uids = {u for b in recs.values() for u in (b.created_by_user_id, b.block_for_user_id) if u}
    names = {u.id: (u.full_name or u.username) for u in (await db.execute(select(User).where(User.id.in_(uids)))).scalars().all()} if uids else {}
    for r, it in zip(rows, items):
        b = recs.get(r.block_record_id)
        if not b:
            continue
        who = names.get(b.created_by_user_id)
        bits = [f"blocked by {who}" if who else "", f"for {names.get(b.block_for_user_id) or b.customer_name}"
                if (b.block_for_user_id or b.customer_name) else "", b.block_id, d(r.created_at)]
        it["sub"] = " · ".join(x for x in [it["sub"]] + bits if x)


def build():
    """Fill CATS once (models import lazily)."""
    global _BUILT
    if _BUILT:
        return
    M = _models()
    Device, Lot, Sale, Return = M["Device"], M["Lot"], M["Sale"], M["Return"]
    crm = M["crm"]

    def dev_base():
        return [Device.is_trashed.isnot(True), Device.deleted_at.is_(None)]

    cat("tag", label="Tags", icon="bi-upc-scan", model=Device, mods=("devices", "stock", "iqc"),
        words=["tag", "tags", "device", "devices", "barcode", "serial", "laptop", "laptops", "unit", "units",
               "stock", "inventory", "item", "items", "piece", "pieces", "machine", "system"],
        ids=[Device.barcode, Device.serial_no], text=[Device.barcode, Device.serial_no, Device.model, Device.brand,
                                                      Device.cpu, Device.sub_category],
        date=Device.created_at, base=dev_base, stage=Device.current_stage,
        fk={"lot": Device.lot_id, "stage": Device.current_stage, "make": Device.brand, "model": Device.model,
            "active": Device.current_stage, "grade": Device.grade, "dtype": Device.device_type},
        row=lambda o: (o.barcode, " · ".join(x for x in (o.brand, o.model, o.serial_no) if x),
                       stage_label(o.current_stage)),
        url=lambda o: f"/devices/{o.barcode}")
    cat("rma", label="RMA Devices", icon="bi-arrow-repeat", model=Device, mods=("rma_devices",),
        words=["rma"], ids=[Device.barcode], text=[Device.barcode, Device.model, Device.brand, Device.serial_no],
        date=Device.updated_at, base=lambda: dev_base() + [Device.current_stage == "rma"],
        row=lambda o: (o.barcode, " · ".join(x for x in (o.brand, o.model) if x), "RMA"),
        url=lambda o: f"/devices/{o.barcode}", open_as="tag")
    cat("replacement", label="Replacements", icon="bi-arrow-left-right", model=Device,
        mods=("scrap_products", "devices", "returns"),
        words=["replacement", "replacements", "replace", "replaced"], ids=[Device.barcode, Device.replace_with_barcode],
        text=[Device.barcode, Device.replace_with_barcode, Device.replaced, Device.model],
        date=Device.updated_at,
        base=lambda: dev_base() + [or_(func.lower(func.coalesce(Device.replaced, "")).like("replaced%"),
                                       and_(Device.replace_with_barcode.isnot(None), Device.replace_with_barcode != ""))],
        row=lambda o: (o.barcode, (f"replaced by {o.replace_with_barcode}" if o.replace_with_barcode else (o.replaced or "replaced"))
                       + (" · " + o.model if o.model else ""), stage_label(o.current_stage)),
        url=lambda o: f"/devices/{o.barcode}", open_as="tag")
    cat("stagemove", label="Stage Movements", icon="bi-signpost-split", model=M["StageMovement"],
        mods=("stage_audit_log", "devices"),
        words=["movement", "movements", "moved", "history", "stage history", "transition", "transitions"],
        ids=[], text=[M["StageMovement"].moved_by, M["StageMovement"].notes], date=M["StageMovement"].moved_at,
        fk={"device": M["StageMovement"].device_id, "user": M["StageMovement"].moved_by,
            "stage": M["StageMovement"].to_stage, "from": M["StageMovement"].from_stage},
        row=lambda o: (f"{stage_label(o.from_stage) or '—'} → {stage_label(o.to_stage)}",
                       f"by {o.moved_by or '—'} · {d(o.moved_at, True)}", ""),
        url=lambda o: None, no_open=True)
    cat("lot", label="Lots", icon="bi-box-seam", model=Lot, mods=("lots",),
        words=["lot", "lots", "batch", "batches", "purchase lot"],
        ids=[Lot.lot_number, Lot.invoice_no, Lot.grn_system_number, Lot.grn_number_new, Lot.e_way_bill, Lot.po_number],
        text=[Lot.lot_number, Lot.supplier_name, Lot.vendor_name, Lot.invoice_no],
        date=Lot.created_at, base=lambda: [Lot.is_trashed.isnot(True)],
        row=lambda o: (o.lot_number, " · ".join(x for x in (o.supplier_name or o.vendor_name, f"{o.qty or 0} pcs") if x),
                       d(o.purchase_date or o.created_at)),
        url=lambda o: f"/lots/{o.id}")
    G = M["GRNImport"]
    cat("grn", label="GRN", icon="bi-receipt", model=G, mods=("grn", "grn_records", "grn_post_iqc"),
        words=["grn", "grns", "goods receipt", "receipt note", "inward", "inwards", "received goods"],
        ids=[G.grn_number, G.invoice_number, G.lot_number, G.e_way_bill, G.po_number],
        text=[G.grn_number, G.sender_name, G.invoice_number, G.lot_number],
        date=G.created_at, base=lambda: [G.is_deleted.isnot(True)],
        row=lambda o: (o.grn_number or o.invoice_number or "GRN", " · ".join(
            x for x in (o.sender_name, o.lot_number, f"{o.quantity or 0} pcs") if x), d(o.grn_date or o.created_at)),
        url=lambda o: f"/grn/view/{o.id}")
    cat("sale", label="Sales", icon="bi-cart-check", model=Sale, mods=("sales_list", "sales", "report_sales"),
        words=["sale", "sales", "sold", "sell", "invoice", "invoices", "bill", "bills", "dispatch", "dispatched"],
        ids=[Sale.sale_number, Sale.invoice_no, Sale.tracking_number],
        text=[Sale.customer_name, Sale.customer_phone, Sale.invoice_no, Sale.sale_number, Sale.sales_person],
        date=Sale.sold_at, status=Sale.delivery_status, base=lambda: [real_sale()],
        fk={"device": Sale.device_id, "user": Sale.sold_by},
        row=lambda o: (o.sale_number or o.invoice_no or "Sale", " · ".join(
            x for x in (o.customer_name, money(o.sale_price), o.invoice_no and f"Inv {o.invoice_no}",
                        (o.sales_person or o.sold_by) and f"by {o.sales_person or o.sold_by}") if x),
            d(o.sold_at)),
        url=lambda o: f"/sales/{o.id}")
    cat("return", label="Returns", icon="bi-arrow-return-left", model=Return, mods=("returns",),
        words=["return", "returns", "returned", "refund", "refunds", "complaint", "complaints"],
        ids=[Return.cn_number, Return.debit_note_number],
        text=[Return.customer_name, Return.customer_phone, Return.reason, Return.cn_number],
        date=Return.return_date, status=Return.approval_status,
        fk={"device": Return.device_id, "sale": Return.sale_id},
        row=lambda o: (o.cn_number or o.customer_name or "Return", " · ".join(
            x for x in (o.customer_name if o.cn_number else "", o.reason, d(o.return_date)) if x)[:90],
                       nice(o.approval_status)),
        url=lambda o: f"/returns/{o.id}/receipt")
    cat("creditnote", label="Credit Notes", icon="bi-journal-minus", model=Return, mods=("credit_note", "returns"),
        words=["credit note", "credit notes", "cn"], ids=[Return.cn_number, Return.payment_invoice],
        text=[Return.cn_number, Return.customer_name], date=Return.return_date, status=Return.cn_stage,
        base=lambda: [or_(Return.cn_stage.isnot(None), and_(Return.cn_number.isnot(None), Return.cn_number != ""))],
        row=lambda o: (o.cn_number or o.payment_invoice or o.customer_name or "Credit Note",
                       " · ".join(x for x in (o.customer_name, nice(o.return_type), money(o.refund_amount),
                                              d(o.return_date)) if x),
                       o.cn_stage or nice(o.approval_status)),
        url=lambda o: f"/returns/{o.id}/receipt", open_as="return")
    DCN = M["DealerCreditNote"]
    cat("dealercn", label="Dealer Credit Notes", icon="bi-journal-minus", model=DCN, mods=("dealers",),
        words=["dealer credit note", "dealer credit notes"], ids=[DCN.credit_number],
        text=[DCN.credit_number, DCN.reason], date=DCN.credit_date,
        fk={"dealer": DCN.dealer_id},
        row=lambda o: (o.credit_number, " · ".join(x for x in (money(o.amount), o.reason) if x),
                       "Applied" if o.is_applied else "Open"),
        url=lambda o: f"/dealers/{o.dealer_id}")
    C = crm.CRMContact
    cat("contact", label="Accounts / Vendors", icon="bi-building", model=C, mods=("crm_contacts",),
        words=["account", "accounts", "vendor", "vendors", "supplier", "suppliers", "customer", "customers",
               "buyer", "buyers", "contact", "contacts", "party", "parties", "company", "companies", "client", "clients"],
        ids=[C.contact_code, C.gstin, C.phone, C.pan],
        text=[C.company_name, C.contact_person, C.phone, C.gstin, C.contact_code, C.city, C.email],
        date=C.created_at, status=C.status, base=lambda: [C.is_trashed.isnot(True)],
        fk={"kyc": C.kyc_verified, "type": C.contact_type, "outstanding": C.outstanding},
        row=lambda o: (o.company_name or o.contact_person or o.contact_code, " · ".join(
            x for x in (o.contact_code, nice(o.contact_type), o.city) if x),
            "KYC ✓" if o.kyc_verified else "KYC pending"),
        url=lambda o: f"/crm/contacts/{o.id}")
    Dl = M["Dealer"]
    cat("dealer", label="Dealers", icon="bi-shop", model=Dl, mods=("dealers", "telecalling"),
        words=["dealer", "dealers", "reseller", "resellers", "shop", "shops", "retailer", "retailers"],
        ids=[Dl.dealer_code, Dl.phone, Dl.gstin],
        text=[Dl.business_name, Dl.contact_person, Dl.first_name, Dl.phone, Dl.city, Dl.gstin, Dl.dealer_code],
        date=Dl.created_at, status=Dl.status, base=lambda: [Dl.trashed_at.is_(None)], fk={"outstanding": Dl.outstanding_amount},
        row=lambda o: (o.business_name or o.contact_person or o.dealer_code or "Dealer",
                       " · ".join(x for x in (o.dealer_code, o.phone, o.city) if x), o.status or ""),
        url=lambda o: f"/dealers/{o.id}")
    SD = crm.CRMSourcingDeal
    cat("sdeal", label="Supplier Deals", icon="bi-briefcase", model=SD, mods=("crm_sourcing",),
        words=["supplier deal", "supplier deals", "sourcing", "sourcing deal", "purchase deal", "procurement",
               "deal", "deals"],
        ids=[SD.deal_number], text=[SD.deal_number, SD.title, SD.assigned_to], date=SD.created_at,
        status=SD.stage, fk={"contact": SD.contact_id, "user": SD.assigned_to, "lot": SD.linked_lot_id, "dstage": SD.stage},
        row=lambda o: (o.deal_number, (o.title or "")[:70], nice(o.outcome or o.stage)),
        url=lambda o: f"/crm/sourcing/{o.id}")
    SO_ = crm.CRMSalesOpportunity
    cat("cdeal", label="Customer Deals", icon="bi-briefcase-fill", model=SO_, mods=("crm_sales_opp",),
        words=["customer deal", "customer deals", "opportunity", "opportunities", "sales deal", "buyer deal",
               "deal", "deals"],
        ids=[SO_.opp_number], text=[SO_.opp_number, SO_.title, SO_.assigned_to], date=SO_.created_at,
        status=SO_.stage, fk={"contact": SO_.contact_id, "user": SO_.assigned_to, "dstage": SO_.stage},
        row=lambda o: (o.opp_number, (o.title or "")[:70], nice(o.outcome or o.stage)),
        url=lambda o: f"/crm/sales/{o.id}")
    Q = crm.CRMQuote
    cat("quote", label="Quotes (CRM)", icon="bi-file-earmark-text", model=Q,
        mods=("crm_sales_opp", "crm_sourcing", "quotations"),
        words=["quote", "quotes", "quotation", "quotations", "offer", "offers", "estimate"],
        ids=[Q.quote_number, Q.utr_number], text=[Q.quote_number, Q.notes], date=Q.created_at, status=Q.status,
        fk={"contact": Q.contact_id, "sdeal": Q.sourcing_deal_id, "cdeal": Q.opportunity_id, "paystatus": Q.payment_status},
        row=lambda o: (o.quote_number, money(o.total_amount), nice(o.status)),
        url=lambda o: f"/crm/quotes/{o.id}")
    DQ = M["DealerQuotation"]
    cat("dquote", label="Dealer Quotations", icon="bi-file-earmark-richtext", model=DQ, mods=("dealers", "quotations"),
        words=["quotation", "quotations", "quote", "quotes", "dealer quotation", "dealer quote"],
        ids=[DQ.quote_number, DQ.payment_ref], text=[DQ.quote_number, DQ.customer_name, DQ.dealer_phone],
        date=DQ.created_at, status=DQ.status, fk={"dealer": DQ.dealer_id, "user": DQ.created_by, "paydue": DQ.payment_verified_at},
        row=lambda o: (o.quote_number, " · ".join(x for x in (o.customer_name, money(o.total_price)) if x),
                       "Payment " + ("Done" if o.payment_verified_at else "Due") if o.payment_status else nice(o.status)),
        url=lambda o: f"/dealer-quotations/{o.id}")
    PO = crm.CRMPurchaseOrder
    cat("po", label="Purchase Orders", icon="bi-bag-check", model=PO, mods=("crm_purchase_orders", "crm_sourcing"),
        words=["purchase order", "purchase orders", "po", "pos"], ids=[PO.po_number, PO.utr_number],
        text=[PO.po_number, PO.notes, PO.supplier_gstin], date=PO.created_at, status=PO.status,
        fk={"contact": PO.contact_id, "sdeal": PO.deal_id, "verified": PO.verified, "paystatus": PO.payment_status},
        row=lambda o: (o.po_number, money(o.total_amount), ("Verified" if o.verified else nice(o.status))),
        url=lambda o: f"/crm/purchase-orders/{o.id}")
    SOR = crm.CRMSalesOrder
    cat("so", label="Sales Orders", icon="bi-receipt-cutoff", model=SOR, mods=("crm_sales_opp",),
        words=["sales order", "sales orders", "so"], ids=[SOR.so_number], text=[SOR.so_number, SOR.notes],
        date=SOR.created_at, status=SOR.status,
        fk={"contact": SOR.contact_id, "cdeal": SOR.deal_id, "verified": SOR.verified},
        row=lambda o: (o.so_number, money(o.total_amount), "Verified" if o.verified else nice(o.status or "open")),
        url=lambda o: f"/crm/sales-orders/{o.id}")
    SP = crm.SupplierPayment
    cat("spay", label="Supplier Payments", icon="bi-cash-coin", model=SP, mods=("finance_supplier", "finance", "crm_sourcing"),
        words=["supplier payment", "supplier payments", "payment made", "payments made", "paid to"],
        ids=[SP.reference_no], text=[SP.reference_no, SP.notes], date=SP.payment_date,
        fk={"contact": SP.contact_id, "po": SP.po_id, "verified": SP.verified},
        row=lambda o: (o.reference_no or "Payment", " · ".join(x for x in (money(o.amount), nice(o.payment_mode)) if x),
                       "Verified" if o.verified else "Not verified"),
        url=lambda o: f"/crm/contacts/{o.contact_id}" if o.contact_id else None)
    CR = crm.CustomerReceipt
    cat("receipt", label="Customer Receipts", icon="bi-wallet2", model=CR, mods=("finance_customer", "finance", "crm_sales_opp"),
        words=["receipt", "receipts", "customer payment", "customer payments", "payment received", "payments received",
               "collection", "collections"],
        ids=[CR.reference_no], text=[CR.reference_no, CR.notes], date=CR.receipt_date,
        fk={"contact": CR.contact_id, "dealer": CR.dealer_id, "verified": CR.verified},
        row=lambda o: (o.reference_no or "Receipt", " · ".join(x for x in (money(o.amount), nice(o.payment_mode)) if x),
                       "Verified" if o.verified else "Not verified"),
        url=lambda o: f"/crm/contacts/{o.contact_id}" if o.contact_id else None)
    RR = crm.DealReopenRequest
    cat("reopen", label="ReOpen Requests", icon="bi-unlock", model=RR, mods=("activity_board", "crm_sourcing", "crm_sales_opp"),
        words=["reopen", "re-open", "reopen request", "reopen requests"], ids=[RR.deal_number],
        text=[RR.deal_number, RR.reason, RR.requested_by], date=RR.requested_at, status=RR.status,
        row=lambda o: (o.deal_number, (o.reason or "")[:80], nice(o.status)),
        url=lambda o: "/activity-board?tab=reopen")
    PR = M["PartRequest"]
    cat("partreq", label="Part Requests", icon="bi-tools", model=PR, mods=("parts_dashboard", "spare_parts", "parts_tracking"),
        words=["part request", "part requests", "parts request", "parts requests", "part requested", "requested parts"],
        ids=[PR.barcode, PR.work_id], text=[PR.barcode, PR.part_name, PR.requested_by, PR.engineer_name, PR.part_category],
        date=PR.created_at, status=PR.status, fk={"device": PR.device_id, "user": PR.requested_by},
        row=lambda o: (o.part_name or o.part_category or "Part", " · ".join(
            x for x in (o.barcode, f"qty {o.qty_requested or 0}", o.requested_by) if x), nice(o.status)),
        url=lambda o: f"/devices/{o.barcode}" if o.barcode else "/parts-dashboard")
    PSR = M["PartSourcingRequest"]
    cat("partsrc", label="Part Sourcing Requests", icon="bi-truck", model=PSR, mods=("parts_dashboard", "spare_parts"),
        words=["part sourcing", "parts sourcing", "sourcing request", "procure parts", "procurement request"],
        ids=[PSR.part_code, PSR.lot_number], text=[PSR.part_name, PSR.part_code, PSR.raised_by],
        date=PSR.created_at, status=PSR.status,
        row=lambda o: (o.part_name or o.part_code or "Part", f"qty {o.qty_requested or 0} · sourced {o.qty_sourced or 0}",
                       nice(o.review_status or o.status)),
        url=lambda o: "/parts-dashboard")
    SPt = M["SparePart"]
    cat("part", label="Spare Parts", icon="bi-cpu", model=SPt, mods=("spare_parts", "pm_spare_parts", "parts_dashboard"),
        words=["part", "parts", "spare", "spares", "spare part", "spare parts", "component", "components"],
        ids=[SPt.part_code, SPt.crate_number], text=[SPt.name, SPt.part_code, SPt.category, SPt.make, SPt.model],
        date=SPt.created_at, base=lambda: [SPt.is_trashed.isnot(True)], fk={"stock": SPt.qty_in_stock},
        row=lambda o: (o.name or o.part_code, " · ".join(x for x in (o.part_code, o.category, o.make) if x),
                       f"{o.qty_in_stock or 0} in stock"),
        url=lambda o: f"/spare-parts/{o.id}/edit")
    PG = M["PartsGRN"]
    cat("partsgrn", label="Parts GRN", icon="bi-receipt", model=PG, mods=("spare_parts",),
        words=["parts grn", "part grn", "parts inward"], ids=[PG.grn_number, PG.invoice_number, PG.po_number,
                                                            PG.eway_bill_number],
        text=[PG.grn_number, PG.vendor_name, PG.invoice_number], date=PG.created_at, status=PG.status,
        base=lambda: [PG.is_trashed.isnot(True)],
        row=lambda o: (o.grn_number or o.invoice_number or "Parts GRN", " · ".join(
            x for x in (o.vendor_name, money(o.invoice_value)) if x), nice(o.status)),
        url=lambda o: f"/parts-grn/{o.id}")
    PS = M["PartSale"]
    cat("partsale", label="Part Sales", icon="bi-bag", model=PS, mods=("part_sales", "parts_sale_request"),
        words=["part sale", "part sales", "parts sale", "parts sold"], ids=[PS.sale_number, PS.invoice_no],
        text=[PS.part_name, PS.customer_name, PS.sale_number, PS.part_code], date=PS.sold_at,
        row=lambda o: (o.sale_number or "Part sale", " · ".join(
            x for x in (o.part_name, o.customer_name, money(o.total_sale_price)) if x), d(o.sold_at)),
        url=lambda o: "/part-sales")
    U = M["User"]
    cat("user", label="Users", icon="bi-person-badge", model=U, mods="admin",
        words=["user", "users", "employee", "employees", "staff", "member", "members", "team", "engineer", "engineers",
               "login", "logins"],
        ids=[U.username, U.email], text=[U.username, U.full_name, U.email, U.designation],
        date=U.created_at,
        row=lambda o: (o.full_name or o.username, " · ".join(x for x in (o.username, nice(o.role)) if x),
                       "Active" if o.status else "Inactive"),
        url=lambda o: f"/admin/users/{o.id}/edit")
    T = M["Ticket"]
    cat("ticket", label="Tickets", icon="bi-life-preserver", model=T, mods=("ticket_board",),
        words=["ticket", "tickets", "issue", "issues", "support"], ids=[T.ticket_id],
        text=[T.ticket_id, T.subject, T.raised_by, T.feedback], date=T.created_at, status=T.status,
        fk={"device": T.device_id},
        row=lambda o: (o.ticket_id, (o.subject or o.feedback or "")[:80], nice(o.status)),
        url=lambda o: f"/ticket-board/{o.ticket_id}")
    PNA = M["DevicePNAPart"]
    cat("pna", label="PNA (Part Not Available)", icon="bi-exclamation-octagon", model=PNA,
        mods=("production_manager", "part_estimation", "devices", "parts_dashboard"),
        words=["pna", "pnas", "part not available", "parts not available", "not available part"],
        ids=[PNA.barcode], text=[PNA.barcode, PNA.part_name, PNA.part_category, PNA.marked_by], date=PNA.marked_at,
        base=lambda: [PNA.is_active.isnot(False)], fk={"device": PNA.device_id, "user": PNA.marked_by},
        row=lambda o: (o.barcode or "Tag", " · ".join(x for x in (o.part_name or o.part_category,
                                                                f"by {o.marked_by}" if o.marked_by else "") if x), d(o.marked_at)),
        url=lambda o: f"/devices/{o.barcode}" if o.barcode else None)
    BI = M["BlockRecordItem"]
    cat("block", label="Block / Hold Tags", icon="bi-lock", model=BI, mods=("block_tags",),
        words=["block", "blocked", "blocks", "hold", "on hold", "onhold", "held", "block tag", "block tags", "reserved"],
        ids=[BI.barcode], text=[BI.barcode, BI.model, BI.lot_number, BI.cpu, BI.notes], date=BI.created_at, status=BI.status,
        fk={"device": BI.device_id, "bstatus": BI.status}, enrich=_enrich_block,
        row=lambda o: (o.barcode, " · ".join(x for x in (o.model, o.cpu, f"{o.ram_gb} GB" if o.ram_gb else "") if x),
                       nice(o.status)),
        url=lambda o: f"/block-tags?q={o.barcode}")
    WO = M["WorkOrder"]
    cat("workorder", label="Work IDs", icon="bi-person-workspace", model=WO, mods=("workid_status",),
        words=["work id", "work ids", "workid", "workids", "work order", "work orders", "job", "jobs", "job card"],
        ids=[WO.work_id], text=[WO.work_id, WO.barcode, WO.assigned_name, WO.assigned_username], date=WO.assigned_at,
        status=WO.status, fk={"user": WO.assigned_username, "device": WO.device_id, "stage": WO.stage},
        row=lambda o: (o.work_id, " · ".join(x for x in (o.barcode, o.assigned_name or o.assigned_username,
                                                       (o.stage or "").upper()) if x), nice(o.status)),
        url=lambda o: f"/workid-status?workid={o.work_id}")
    RN = M["RentalRecord"]
    cat("rental", label="Rentals / Returnables", icon="bi-calendar2-range", model=RN, mods=("rentals",),
        words=["rental", "rentals", "returnable", "returnables", "rent", "challan", "dc", "delivery challan"],
        ids=[RN.rental_number, RN.delivery_challan, RN.invoice_number], text=[RN.rental_number, RN.customer_company, RN.person_name, RN.phone],
        date=RN.created_at, status=RN.status,
        row=lambda o: (o.rental_number, " · ".join(x for x in (o.customer_company or o.person_name,
                                                             f"{o.total_quantity or 0} pcs") if x), nice(o.status)),
        url=lambda o: f"/rentals/{o.id}")
    crm_ = M["crm"]
    OWN = {
        "tag": [Device.assigned_to_user_id], "rma": [Device.assigned_to_user_id], "replacement": [Device.assigned_to_user_id],
        "stagemove": [M["StageMovement"].moved_by], "sale": [Sale.sold_by, Sale.sales_person_username, Sale.sales_person],
        "return": [Return.processed_by], "creditnote": [Return.processed_by], "dealercn": [M["DealerCreditNote"].created_by],
        "contact": [crm_.CRMContact.assigned_to, crm_.CRMContact.created_by],
        "dealer": [M["Dealer"].assigned_to, M["Dealer"].sales_owner_username, M["Dealer"].added_by],
        "sdeal": [crm_.CRMSourcingDeal.assigned_to, crm_.CRMSourcingDeal.created_by],
        "cdeal": [crm_.CRMSalesOpportunity.assigned_to, crm_.CRMSalesOpportunity.created_by],
        "quote": [crm_.CRMQuote.created_by], "dquote": [M["DealerQuotation"].created_by],
        "po": [crm_.CRMPurchaseOrder.created_by, crm_.CRMPurchaseOrder.issued_by], "so": [crm_.CRMSalesOrder.created_by],
        "spay": [crm_.SupplierPayment.created_by], "receipt": [crm_.CustomerReceipt.created_by],
        "reopen": [crm_.DealReopenRequest.requested_by, crm_.DealReopenRequest.account_manager],
        "partreq": [M["PartRequest"].requested_by], "partsrc": [M["PartSourcingRequest"].raised_by],
        "partsgrn": [M["PartsGRN"].created_by], "partsale": [M["PartSale"].sold_by, M["PartSale"].sales_person],
        "grn": [M["GRNImport"].created_by], "lot": [Lot.created_by], "user": [M["User"].username],
        "ticket": [M["Ticket"].raised_by, M["Ticket"].assignee], "rental": [M["RentalRecord"].created_by],
        "pna": [M["DevicePNAPart"].marked_by], "workorder": [M["WorkOrder"].assigned_username],
    }
    for k, cols in OWN.items():
        if k in CATS:
            CATS[k].setdefault("fk", {})["user"] = tuple(cols)
    _BUILT = True


# "sales by customer", "stage wise tags", "top 10 models sold" (2026-12-08)
DIM_WORDS = {
    "stage": ["stage", "stages", "status", "statuses"], "make": ["make", "makes", "brand", "brands", "company wise"],
    "model": ["model", "models"], "category": ["category", "categories", "type", "types"], "grade": ["grade", "grades"],
    "entity": ["entity", "entities"], "customer": ["customer", "customers", "buyer", "buyers", "client", "clients", "party", "parties"],
    "person": ["sales person", "salesperson", "sales persons", "seller", "sellers", "executive", "executives", "owner",
               "owners", "manager", "managers", "engineer", "engineers", "user", "users", "person", "people", "employee",
               "employees", "staff"],
    "state": ["state", "states", "region", "regions"], "city": ["city", "cities"], "channel": ["channel", "channels"],
    "reason": ["reason", "reasons"], "supplier": ["supplier", "suppliers", "vendor", "vendors"], "part": ["part", "parts"],
    "zone": ["zone", "zones", "location", "locations"], "ram": ["ram", "memory"], "cpu": ["processor", "processors", "cpu"],
    "gen": ["generation", "generations", "gen"], "sto": ["storage", "hard drive", "ssd"],
    "lot": ["lot", "lots"], "day": ["day", "date", "daily", "day wise", "datewise"], "month": ["month", "monthly", "months"],
}


def dims_for(key):
    """{dimension: (label, column, join) } for one list; join = (model, onclause) or None."""
    M = _models()
    Device = M["Device"]
    c = CATS[key]
    m = c["model"]
    out = {}

    def col(name):
        return getattr(m, name) if name in m.__table__.columns else None
    if key in ("tag", "rma", "replacement"):
        out.update(stage=("Stage", m.current_stage, None), make=("Make", m.brand, None), model=("Model", m.model, None),
                   category=("Category", m.sub_category, None), grade=("Grade", m.grade, None), entity=("Entity", m.entity, None),
                   zone=("Zone",) + _zone_dim(), ram=("RAM", _spec_expr("ram"), None), cpu=("Processor", _spec_expr("cpu"), None),
                   gen=("Generation", _spec_expr("gen"), None), sto=("Storage", _spec_expr("sto"), None))
    if key == "sale":
        out.update(customer=("Customer", m.customer_name, None), person=("Sales person", m.sales_person, None),
                   state=("State", m.customer_state, None), channel=("Channel", m.sale_channel, None),
                   make=("Make", Device.brand, (Device, m.device_id == Device.id)),
                   model=("Model", Device.model, (Device, m.device_id == Device.id)),
                   category=("Category", Device.sub_category, (Device, m.device_id == Device.id)))
    if key in ("return", "creditnote"):
        out.update(reason=("Reason", m.reason, None), category=("Type", m.return_type, None),
                   stage=("Approval", m.approval_status, None), customer=("Customer", m.customer_name, None))
    if key == "workorder":
        out.update(person=("Engineer", m.assigned_name, None), stage=("Stage", m.stage, None))
    if key == "partreq":
        out.update(part=("Part", m.part_name, None), person=("Requested by", m.requested_by, None),
                   stage=("Status", m.status, None), category=("Category", m.part_category, None))
    if key == "dquote":
        out.update(customer=("Customer", m.customer_name, None), person=("Created by", m.created_by, None),
                   stage=("Status", m.status, None))
    if key in ("sdeal", "cdeal"):
        out.update(stage=("Stage", m.stage, None), person=("Account manager", m.assigned_to, None))
    if key == "lot":
        out.update(supplier=("Supplier", m.supplier_name, None), person=("Created by", m.created_by, None))
    if key in ("contact", "dealer"):
        out.update(state=("State", m.state, None), city=("City", m.city, None))
        if key == "contact":
            out["category"] = ("Type", m.contact_type, None)
        else:
            out["category"] = ("Type", m.dealer_type, None)
    if key == "grn":
        out.update(supplier=("Sender", m.sender_name, None), entity=("Entity", m.entity, None))
    if key == "part":
        out.update(category=("Category", m.category, None), make=("Make", m.make, None))
    if key == "ticket":
        out.update(stage=("Status", m.status, None), person=("Assignee", m.assignee, None), category=("Type", m.ticket_type, None))
    if key == "stagemove":
        out.update(person=("Moved by", m.moved_by, None), stage=("To stage", m.to_stage, None))
    if key == "partsale":
        out.update(part=("Part", m.part_name, None), customer=("Customer", m.customer_name, None))
    if c.get("date") is not None:
        out["day"] = ("Day", func.date(c["date"]), None)
        out["month"] = ("Month", func.to_char(c["date"], "YYYY-MM"), None)
    return out


SUM_COL = {"sale": "sale_price", "dquote": "total_price", "quote": "total_amount", "po": "total_amount",
           "so": "total_amount", "spay": "amount", "receipt": "amount", "partsale": "total_sale_price",
           "return": "refund_amount", "lot": "qty"}


async def aggregate(db, user, p, key, dim):
    c = CATS[key]
    ds = dims_for(key)
    if dim not in ds:
        names = ", ".join(sorted(ds)) or "none"
        return None, f"{c['label']} can't be grouped by {dim} — try: {names}."
    label, gcol, join = ds[dim]
    w = _where(c, p, p.get("_filters"))
    sc = SUM_COL.get(key)
    cols = [gcol, func.count()]
    if sc:
        cols.append(func.sum(getattr(c["model"], sc)))
    q = select(*cols).select_from(c["model"])
    if join:
        q = q.join(join[0], join[1], isouter=len(join) > 2)
    order = gcol.desc() if dim in ("day", "month") else (func.count().desc() if not (sc and p.get("by_value")) else
                                                         func.sum(getattr(c["model"], sc)).desc().nullslast())
    rows = (await db.execute(q.where(*w).group_by(literal_column("1")).order_by(order).limit(max(p.get("limit", 10), 10)))).all()
    fk = c.get("fk") or {}
    drill_key = {"stage": "stage", "make": "make", "model": "model", "person": "user"}.get(dim)
    items = []
    total = 0
    for r in rows:
        v, n = r[0], r[1]
        total += n
        shown = stage_label(v) if (dim == "stage" and key in ("tag", "rma", "replacement", "stagemove")) else (
            d(v) if isinstance(v, (date, datetime)) else (nice(v) if dim in ("stage", "category", "channel") else (ev(v) or "")))
        if dim in ("zone", "ram", "sto", "gen", "cpu") and v is not None:
            from models.location import ZONE_LABELS
            from utils.device_spec import gb_text
            shown = ({z.value: l for z, l in ZONE_LABELS.items()}.get(v, v) if dim == "zone" else gb_text(v) if dim in ("ram", "sto")
                     else f"Gen {v}" if dim == "gen" else str(v))
        badge = f"{n:,}" + (f" · {money(r[2])}" if sc and sc not in ("qty",) and len(r) > 2 and r[2] else "")
        it = {"label": str(shown or ("Unassigned" if dim == "person" else "—")), "sub": "", "badge": badge}
        f = dict(_carry(p), **{k: x for k, x in (p.get("_filters") or {}).items() if k in SPEC_KEYS or k == "active"})
        if dim in ("zone", "ram", "sto", "gen") and v is not None:
            f[dim] = str(v)
            it["ask"] = {"cat": key, "filters": f, "offset": 0}
        elif dim in ("zone", "ram", "sto", "gen"):
            it["label"] = "Not set"
        elif not join and drill_key and drill_key in fk and v is not None:
            f[drill_key] = ev(v)
            it["ask"] = {"cat": key, "filters": f, "offset": 0}
        elif not join and v is not None and dim not in ("day", "month"):
            f["q"] = str(ev(v))[:60]
            it["ask"] = {"cat": key, "filters": f, "offset": 0}
        elif dim == "day" and v is not None:
            f["date_from"] = f["date_to"] = v.isoformat() if hasattr(v, "isoformat") else str(v)
            it["ask"] = {"cat": key, "filters": f, "offset": 0}
        items.append(it)
    return {"title": f"{c['label']} by {label.lower()}", "icon": "bi-bar-chart", "total": total, "items": items}, None


# words that pick a special answer instead of a table
SPECIAL = {
    "approvals": ["approval", "approvals", "approve", "pending approval", "pending approvals", "awaiting approval",
                  "verify", "verification", "to verify", "unverified", "not verified"],
    "documents": ["document", "documents", "doc", "docs", "file", "files", "attachment", "attachments", "kyc",
                  "eway", "e-way", "ewaybill", "e-way bill", "eway bill", "pdf", "photo", "photos", "copy",
                  "gst certificate", "pan card", "cheque", "msme", "aadhaar"],
    "productivity": ["productivity", "team productivity", "performance", "efficiency", "output", "work done",
                     "who did", "who worked", "engineer report", "team report", "kpi", "kpis"],
    "help": ["help", "hi", "hello", "hey", "what can you do", "commands", "menu", "start"],
}
STOP = set("""a an the of for to in on at by with from and or is are was were be been me my our us show list give
get find search fetch tell please pls plz all any some details detail info information about which what who whom
whose where when how latest recent last new newest top i want need see view open display can you could would do does
did there it its this that these those of number no status stage current currently now today yesterday week month
year days day between till until upto up since than more less count many much total wise export exports download
excel csv xlsx spreadsheet extract data report reports sheet including include incl plus records howmany kitne kitna passed moved went gone shifted
transferred record records entry entries list lists summary
register registry log logs overview statement statements particular particulars kindly know check tell done marked mark
we us our person persons did does sell selling right currently nos qty quantity stuff things everything tasks work""".split())
GENERIC_WORDS = {"item", "items", "unit", "units", "piece", "pieces", "stock", "inventory", "system", "machine",
                 "customer", "customers", "buyer", "buyers", "client", "clients", "party", "parties", "company",
                 "companies", "deal", "deals", "user", "users", "member", "members", "team", "part", "parts"}
# "laptops", "monitors" … → Device.device_type (2026-12-11)
DEVICE_TYPE_WORDS = [(r"\b(laptops?|notebooks?)\b", "Laptop"), (r"\b(tft\s+monitors?|monitors?|tfts?)\b", "TFT Monitor"),
                     (r"\b(desktops?)\b", "Desktop"), (r"\b(tablets?|ipads?)\b", "Tablet"),
                     (r"\b(mini\s*-?\s*pcs?|tiny pcs?)\b", "Mini PC"),
                     (r"\b(mobiles?|smartphones?)\b(?!\s*(number|no\b|num\b))", "Mobile"),
                     (r"\b(servers?)\b", "Server"), (r"\b(all[- ]in[- ]ones?|aios?)\b", "All-in-One"),
                     (r"\b(routers?)\b", "Router"), (r"\b(printers?)\b", "Printer")]

STATUS_WORDS = {
    "pending": "pending", "approved": "approved", "rejected": "rejected", "open": "open", "closed": "closed",
    "solved": "solved", "won": "won", "lost": "lost", "paid": "paid", "unpaid": "pending", "due": "due",
    "verified": "verified", "unverified": "unverified", "cancelled": "cancelled", "canceled": "cancelled",
    "draft": "draft", "issued": "issued", "received": "received", "handed": "handed_over", "procure": "procure",
    "active": "active", "inactive": "inactive", "released": "released", "delivered": "delivered", "complete": "complete", "completed": "complete",
}
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


# ───────────────────────── zone / age / spec / low stock (2026-12-23) ─────────────────────────
# Filters a question can add that are not plain columns. They travel like the
# other list filters (show more, Show All, Download), as short text values.
TAG_SPEC = ("zone", "ram", "sto", "gen", "agedays", "stagedays", "oldest")
PART_SPEC = ("lowstock",)
SPEC_KEYS = TAG_SPEC + PART_SPEC
_ZONE_ALIASES = {"trc": "trc floor", "plant floor": "plant-floor"}


def _zone_words():
    from models.location import ZONE_PICK_LABELS
    out = {str(l).lower(): z.value for z, l in ZONE_PICK_LABELS.items() if str(l).lower() != "rental"}
    out.update({a: out[b] for a, b in _ZONE_ALIASES.items() if b in out and a != "trc"})
    return out


def _spec_read(low):
    """(filters, words used, basis) from "16gb ram", "11th gen", "in TRC floor",
    "older than 60 days", "waiting more than 5 days", "low stock"."""
    f, used = {}, []

    def hit(rx):
        m = re.search(rx, low)
        if m:
            used.append(m.group(0).strip())
        return m
    if hit(r"\b(low (?:in )?stock|below (?:the )?min(?:imum)?(?: stock)?|running (?:low|out)|need(?:s)? reorder(?:ing)?|to reorder|low quantity)\b"):
        f["lowstock"] = "1"
    elif hit(r"\bout of stock\b"):
        f["lowstock"] = "0"
    m = hit(r"\b(?:for |since |from )?(?:older than|more than|over|above|longer than)\s+(\d{1,4})\s*(day|week|month)s?(?:\s+old)?\b") \
        or hit(r"\b(\d{1,4})\s*(day|week|month)s?\s+old\b")
    if m:
        n = int(m.group(1)) * {"day": 1, "week": 7, "month": 30}[m.group(2)]
        w = re.search(r"\b(waiting|stuck|not moved|no movement|idle|pending)\b", low)
        if w:
            used.append(w.group(0))
        f["_age"], f["_wait"] = str(n), "1" if w else ""
    elif hit(r"\boldest\b") or re.search(r"\bold (tags?|stock|devices?|laptops?|items?)\b", low):
        if "oldest" not in low:
            used.append("old")
        f["oldest"] = "1"
    m = hit(r"\b(\d{1,4})\s*(gb|tb)\s*(?:of\s+)?(ram|memory|ssd|hdd|nvme|storage|hard drive|hard disk|disk)\b") \
        or hit(r"\b(\d{1,4})\s*(gb|tb)\b")
    while m:
        n = int(m.group(1)) * (1024 if m.group(2) == "tb" else 1)
        kind = m.group(3) if m.lastindex and m.lastindex >= 3 else ""
        f["ram" if kind in ("ram", "memory") or (not kind and n <= 64) else "sto"] = str(n)
        low = low.replace(m.group(0), " ", 1)
        m = hit(r"\b(\d{1,4})\s*(gb|tb)\s*(?:of\s+)?(ram|memory|ssd|hdd|nvme|storage|hard drive|hard disk|disk)?\b")
    m = hit(r"\b(\d{1,2})\s*(?:st|nd|rd|th)\s*(?:gen|generation)?\b(?!\s*(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|floor|of))") \
        or hit(r"\bgen(?:eration)?\s*(\d{1,2})\b")
    if m:
        f["gen"] = str(int(m.group(1)))
    for nm, z in sorted(_zone_words().items(), key=lambda x: -len(x[0])):
        if hit(r"\b" + re.escape(nm) + r"\b(?:\s+zone)?"):
            f["zone"] = z
            break
    return f, used


def _digits(col, rx):
    return func.cast(func.substring(col, rx), Integer)


def _size_expr(size_col, gb_col, summary_col):
    """GB as a number: the size text first (as every screen shows it), else the GB field."""
    rx, tb = literal_column(r"'^\s*(\d{1,5})\s*(?:[Gg][Bb]?)?\s*$'"), literal_column(r"'^\s*(\d{1,2})\s*[Tt][Bb]?\s*$'")
    return func.coalesce(_digits(size_col, rx), _digits(size_col, tb) * literal_column("1024"), func.cast(gb_col, Integer),
                         _digits(summary_col, literal_column(r"'^\s*(\d{1,5})\s*[Gg][Bb]'")))


def _latest_loc():
    """device_id → its latest logged location (one pass; the log has no index per tag)."""
    from models.location import DeviceLocationLog as LL
    return select(LL.device_id, LL.location_id).distinct(LL.device_id).order_by(LL.device_id, LL.logged_at.desc()).subquery()


def _zone_dim():
    """(zone column, join) for "tags by zone". A tag with no location log uses its own location."""
    from models.location import StorageLocation as SL
    Device = _models()["Device"]
    latest = _latest_loc()
    z = select(latest.c.device_id, func.cast(SL.zone, String).label("zone")).outerjoin(SL, SL.id == latest.c.location_id).subquery()
    own = select(func.cast(SL.zone, String)).where(SL.id == Device.location_id).correlate(Device).scalar_subquery()
    return case((z.c.device_id.is_(None), own), else_=z.c.zone), (z, z.c.device_id == Device.id, True)


def _zone_clause(v):       # the same rule as All Inventory's Zone filter
    from models.location import StorageLocation as SL, ZoneType
    Device = _models()["Device"]
    try:
        locs = select(SL.id).where(SL.zone == ZoneType(v))
    except ValueError:
        return False
    latest = _latest_loc()
    return or_(Device.id.in_(select(latest.c.device_id).where(latest.c.location_id.in_(locs))),
               and_(~Device.id.in_(select(latest.c.device_id)), Device.location_id.in_(locs)))


def _spec_expr(kind):
    """SQL value of a tag's RAM / storage / generation / processor."""
    Device = _models()["Device"]
    if kind == "ram":
        return _size_expr(Device.total_ram_size, Device.ram_gb, Device.ram_summary)
    if kind == "sto":
        return _size_expr(Device.total_hdd_size, Device.storage_gb, Device.hdd_summary)
    if kind == "gen":
        return _digits(Device.generation, literal_column(r"'(\d{1,2})'"))
    if kind == "cpu":
        return func.coalesce(func.substring(func.lower(Device.cpu), literal_column("'i[3579]'")), Device.cpu)
    if kind == "since":    # when the tag entered the stage it is in now
        SM = _models()["StageMovement"]
        return select(func.max(SM.moved_at)).where(SM.device_id == Device.id, SM.to_stage == Device.current_stage) \
            .correlate(Device).scalar_subquery()


def _spec_clause(c, k, v):
    v = str(v)
    if k == "lowstock":
        if c["key"] != "part":
            return None
        m = c["model"]
        from models.part_sales import PartSaleRequest as PS   # live stock, as on Parts Manager: less approved part sales
        sold = select(func.coalesce(func.sum(PS.qty_requested), 0)).where(PS.part_id == m.id, PS.status == "approved") \
            .correlate(m).scalar_subquery()
        return m.qty_in_stock - sold <= (0 if v == "0" else func.coalesce(m.min_stock_alert, 0))
    if c["key"] not in ("tag", "rma", "replacement") or k == "oldest":
        return None
    if k == "zone":
        return _zone_clause(v)
    try:
        n = int(v)
    except ValueError:
        return False
    if k in ("ram", "sto", "gen"):
        return _spec_expr(k).in_((1000, 1024) if n in (1000, 1024) else (n,))
    cut = datetime.combine(app_now().date() - timedelta(days=n), datetime.min.time())
    return (c["model"].created_at if k == "agedays" else _spec_expr("since")) < cut


def _spec_bits(f):
    f = f or {}
    from models.location import ZONE_LABELS
    zl = {z.value: l for z, l in ZONE_LABELS.items()}
    from utils.device_spec import gb_text
    out = []
    if f.get("zone"):
        out.append(zl.get(f["zone"], f["zone"]))
    if f.get("ram"):
        out.append(f"{gb_text(f['ram'])} RAM")
    if f.get("sto"):
        out.append(f"{gb_text(f['sto'])} storage")
    if f.get("gen"):
        out.append(f"Generation {f['gen']}")
    if f.get("agedays"):
        out.append(f"added more than {f['agedays']} days ago")
    if f.get("stagedays"):
        out.append(f"in the same stage for more than {f['stagedays']} days")
    if f.get("lowstock"):
        out.append("out of stock" if str(f["lowstock"]) == "0" else "at or below minimum stock")
    return out


def _old_first(f):
    return any((f or {}).get(k) for k in ("agedays", "stagedays", "oldest"))


def _order(c, f):
    """Newest first; the oldest first when the question is about age."""
    if c["key"] == "part" and (f or {}).get("lowstock"):
        return c["model"].qty_in_stock.asc()
    if _old_first(f) and c["key"] in ("tag", "rma", "replacement"):
        return (_spec_expr("since") if f.get("stagedays") else c["model"].created_at).asc().nullslast()
    return (c.get("date") if c.get("date") is not None else c["model"].id).desc().nullslast()


# ───────────────────────── sentence reading ─────────────────────────
def _norm(text):
    t = (text or "").strip()
    t = re.sub(r"[“”\"']", " ", t)
    return re.sub(r"\s+", " ", t)


def _close(word, vocab, cutoff=0.84):
    if len(word) < 4:
        return None
    srt = sorted(word)
    for v in vocab:   # swapped letters: "slaes" → sales, "quotatoins" → quotations
        if len(v) == len(word) and sorted(v) == srt:
            return v
    m = difflib.get_close_matches(word, vocab, n=1, cutoff=cutoff)
    return m[0] if m else None


def parse_dates(low):
    """(from, to, words used) for today / yesterday / this week / last month /
    last 7 days / in november / 01-12-2026 to 05-12-2026 / since 1 dec."""
    today = app_now().date()
    used = []
    rng = None

    def hit(pat):
        m = re.search(pat, low)
        if m:
            used.append(m.group(0))
        return m
    if hit(r"\btoday\b"):
        rng = (today, today)
    elif hit(r"\byesterday\b"):
        y = today - timedelta(days=1)
        rng = (y, y)
    elif hit(r"\b(this|current) week\b"):
        rng = (today - timedelta(days=today.weekday()), today)
    elif hit(r"\blast week\b"):
        s = today - timedelta(days=today.weekday() + 7)
        rng = (s, s + timedelta(days=6))
    elif hit(r"\b(this|current) month\b"):
        rng = (today.replace(day=1), today)
    elif hit(r"\b(last|previous) month\b"):
        e = today.replace(day=1) - timedelta(days=1)
        rng = (e.replace(day=1), e)
    elif hit(r"\b(this|current) year\b"):
        rng = (today.replace(month=1, day=1), today)
    else:
        m = hit(r"\b(?:last|past|previous)\s+(\d{1,3})\s+(day|days|week|weeks|month|months)\b")
        if m:
            n, u = int(m.group(1)), m.group(2)
            days = n * (7 if u.startswith("week") else 30 if u.startswith("month") else 1)
            rng = (today - timedelta(days=days - 1), today)
    if rng is None:
        ds = re.findall(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})\b", low)
        dates = []
        for a, b, c in ds:
            try:
                yv = int(c) + (2000 if len(c) == 2 else 0)
                dates.append(date(yv, int(b), int(a)))
            except ValueError:
                pass
        if dates:
            used += [m.group(0) for m in re.finditer(r"\b\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}\b", low)]
            rng = (min(dates), max(dates)) if len(dates) > 1 else (
                (dates[0], today) if re.search(r"\b(since|after|from)\b", low) else (dates[0], dates[0]))
    if rng is None:   # "3 dec", "3rd december 2026", "dec 3", "1 dec to 5 dec"
        pats = (r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)(?:uary|ruary|ch|il|e|y|ust|t|tember|ober|ember|em)?\.?(?:\s+(\d{4}))?\b",
                r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)(?:uary|ruary|ch|il|e|y|ust|t|tember|ober|ember|em)?\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?\b")
        found = []
        for pat in pats:
            for m in re.finditer(pat, low):
                g = m.groups()
                dd, mon = (g[0], g[1]) if g[0].isdigit() else (g[1], g[0])
                try:
                    mo = MONTHS[mon]
                    yv = int(g[2]) if g[2] else (today.year if (mo, int(dd)) <= (today.month, today.day) else today.year - 1)
                    found.append(date(yv, mo, int(dd)))
                    used.append(m.group(0))
                except (ValueError, KeyError):
                    pass
            if found:
                break
        if found:
            rng = (min(found), max(found)) if len(found) > 1 else (
                (found[0], today) if re.search(r"\b(since|after)\b", low) else (found[0], found[0]))
    if rng is None:
        m = hit(r"\b(?:in|of|during)?\s*(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)(?:uary|ruary|ch|il|e|y|ust|t|tember|ober|ember|em)?\s*(\d{4})?\b")
        if m and m.group(1) in MONTHS and (m.group(0).strip().startswith(("in", "of", "during")) or m.group(2)
                                         or len(m.group(0).strip()) > 3):
            mo = MONTHS[m.group(1)]
            yv = int(m.group(2)) if m.group(2) else (today.year if mo <= today.month else today.year - 1)
            s = date(yv, mo, 1)
            e = (date(yv + (mo == 12), mo % 12 + 1, 1) - timedelta(days=1))
            rng = (s, min(e, today) if e > today else e)
        elif m:
            used.pop()
    return rng, used


def parse(text, user):
    """Read a sentence → dict(intent, cats, ids, terms, date, status, stage, make, limit)."""
    build()
    raw = _norm(text)
    low = raw.lower()
    out = {"raw": raw, "intent": "list", "cats": [], "terms": [], "date": None, "status": None,
           "stage": None, "make": None, "special": None, "tokens": [], "grade": None}
    if re.search(r"\b(export|download|excel|csv|xlsx|spreadsheet|extract)\b", low) and not re.search(
            r"\b(invoice|kyc|file|document|eway|e-way|photo)\b", low):
        out["intent"] = "export"
    elif re.search(r"\b(how many|count|number of|total no|kitne|kitna)\b", low):
        out["intent"] = "count"
    rng, used = parse_dates(low)
    out["date"] = rng
    sa = re.search(r"\b(show|view|see|open|display|give me)\s+(all|more|full|complete|entire|whole)(\s+list(\s+of)?)?\b", low)
    out["show_all"] = bool(sa)
    if sa:
        used.append(sa.group(0))
    # deal stage: "deals at purchase order approval", "deals in negotiation" (2026-12-08)
    from models.crm import SOURCING_STAGES, SALES_STAGES
    if re.search(r"\b(deal|deals|opportunit|approval|approvals|waiting|stuck|pending|stage)\w*", low):
        names = {}
        for kind, stages in (("sdeal", SOURCING_STAGES), ("cdeal", SALES_STAGES)):
            for k, lab in stages:
                if k in ("lead",):
                    continue
                for nm in {lab.lower(), k.replace("_", " ")}:
                    names.setdefault(nm, {})[kind] = k
        for nm in sorted(names, key=len, reverse=True):
            if re.search(r"\b" + re.escape(nm) + r"\b", low):
                out["deal_stage"] = names[nm]
                out["deal_stage_label"] = nm
                used.append(nm)
                break
    if re.search(r"\b(payment|payments|paid|unpaid|dues|due amount|outstanding|receivable|receivables|payable|payables|collection)\b", low) \
            and not out.get("deal_stage"):
        out["special"] = "payments"
        used += [m.group(0) for m in re.finditer(r"\b(payment|payments|paid|unpaid|dues|outstanding|receivables?|payables?|collection)\b", low)]
    inc = re.search(r"\b(including|include|incl\.?|with|plus|and also|along with)\s+(the\s+)?(scrapped|scrap|scraps|inactive|disabled|trashed|deleted)(\s+(ones|items|tags|users|records))?\b", low)
    if inc:   # "tags including scrapped" = everything, not only the scrapped ones
        used.append(inc.group(0))
        low = low.replace(inc.group(0), " all records ")
    out["include_all"] = bool(re.search(r"\b(trashed|deleted|inactive|disabled|scrapped|scrap|scraps|including all|incl\.? all|"
                                        r"all records|everything|with inactive|with scrapped)\b", low))
    xspec, spec_used = _spec_read(low)
    for u in sorted(spec_used, key=len, reverse=True):
        low = re.sub(r"(?<![\w-])" + re.escape(u) + r"(?![\w-])", " ", low, count=1)
    out["mine"] = bool(re.search(r"\b(my|mine|assigned to me|i have|i did|i made|i raised|i created)\b", low))
    doc_hit = re.search(r"\b(invoice|invoices|bill|bills|challan|challans|dc|e-?way|ewaybill|eway bill|kyc|gst certificate|"
                        r"pan card|cheque|payment proof|po copy)\b", low)
    doc_verb = re.search(r"\b(download|print|get|give|send|share|need|copy|copies|pdf|file|files|attach|attachment)\b", low)
    if doc_hit and doc_verb:
        out["special"] = "documents"
        out["intent"] = "list"
    # grouping: "by customer", "customer wise", "top 10 models", "most sold make"
    grp = None
    for dim, ws in DIM_WORDS.items():
        for w in sorted(ws, key=len, reverse=True):
            e = re.escape(w)
            if re.search(r"\b(by|per|each|every|top\s*\d*|most|best|highest|lowest|least|summary of|breakdown of)\s+(?:[a-z]+\s+){0,2}" + e + r"\b", low) \
                    or re.search(r"\b" + e + r"\s*-?\s*wise\b", low):
                grp = (dim, w)
                break
        if grp:
            break
    if not grp and re.search(r"\b(summary|breakdown|overview|distribution)\b", low):
        grp = ("stage", "")
    if grp:
        out["group"] = grp[0]
        out["by_value"] = bool(re.search(r"\b(value|amount|revenue|worth|rupees|rs|price)\b", low))
        if grp[1]:
            used.append(grp[1])
        used += [m.group(0) for m in re.finditer(r"\b(by|per|wise|top|most|best|highest|lowest|least|summary|breakdown|"
                                                 r"overview|distribution|each|every|value|amount|revenue|worth)\b", low)]
    # "available", "in stock", typos too (2026-12-08)
    av = re.search(r"\b(available|availble|avialable|aviable|avaiable|avilable|avail|in stock|instock|on hand|left)\b", low)
    out["available"] = bool(av)
    if av:
        used += [m.group(0) for m in re.finditer(r"\b(available|availble|avialable|aviable|avaiable|avilable|avail|in stock|instock|on hand|left)\b", low)]
    if re.search(r"\b(for sale|for sell|to sell|sellable|saleable)\b", low):
        out["for_sale"] = True
        used += [m.group(0) for m in re.finditer(r"\b(ready for sale|ready to sale|ready to sell|for sale|for sell|to sell|sellable|saleable)\b", low)]
    # Grade (2026-12-11): "grade a", "a grade", "grade b tags" → a Grade filter on tags
    gm = None if out.get("group") == "grade" else (
        re.search(r"\bgrade\s*[-:]?\s*([a-e])\b", low) or re.search(r"\b([a-e])\s*[- ]\s*grade\b", low))
    if gm:
        out["grade"] = gm.group(1).upper()
        used.append(gm.group(0))
    # Device type (2026-12-11): "laptops", "monitors", "desktops" … → a Device Type filter on tags
    for rx_dt, val in DEVICE_TYPE_WORDS:
        dm = re.search(rx_dt, low)
        if dm:
            out["dtype"] = val
            out["_dtype_word"] = dm.group(0)
            if val != "Laptop":          # "laptop(s)" stays a tag word; the others are dropped from the free words
                used.append(dm.group(0))
            break
    rest = re.sub(r"^(open|go to|goto|take me to|show)\s+", "", low)   # leading verb, not the "open" status
    for u in sorted(set(used), key=len, reverse=True):
        rest = re.sub(r"(?<![\w-])" + re.escape(u) + r"(?![\w-])", " ", rest)
    # phrases first (multi-word category words)
    scores = {}
    phrase_used = []
    allwords = []
    for k, c in CATS.items():
        for w in c["words"]:
            allwords.append(w)
            if " " in w and re.search(r"\b" + re.escape(w) + r"\b", rest):
                scores[k] = scores.get(k, 0) + 3
                phrase_used.append(w)
    for k, ws in SPECIAL.items():
        for w in ws:
            if " " in w and re.search(r"\b" + re.escape(w) + r"\b", rest):
                out["special"] = out["special"] or k
                phrase_used.append(w)
    for w in sorted(phrase_used, key=len, reverse=True):
        rest = re.sub(r"\b" + re.escape(w) + r"\b", " ", rest)
    single = sorted({w for w in allwords if " " not in w})
    special_single = {w: k for k, ws in SPECIAL.items() for w in ws if " " not in w}
    from models.device import STAGE_LABELS
    stage_names = {str(v).lower(): k for k, v in STAGE_LABELS.items()}
    stage_names.update({ev(k).replace("_", " "): k for k in STAGE_LABELS})
    from models.device import DeviceStage as _DS
    for alias, key in (("l1/l2", "l1"), ("l1 l2", "l1"), ("l1-l2", "l1"), ("l3/l4", "l3"), ("l3 l4", "l3"), ("l3-l4", "l3"),
                       ("stress", "qc_check"), ("stress qc", "qc_check"), ("cosmetic", "cosmetic_received"),
                       ("fqc", "final_qc"), ("final qc", "final_qc"), ("ready", "ready_to_sale"), ("stock in", "stock_in"),
                       ("production", "trc_production"), ("trc", "trc_production"), ("scrap", "scrapped"), ("rent", "on_rent")):
        try:
            stage_names.setdefault(alias, _DS(key))
        except ValueError:
            pass
    for name, k in list(stage_names.items()):   # "ready for sale" = "Ready to Sale", "rma devices" = "rma"
        stage_names.setdefault(name.replace(" to ", " for "), k)
        stage_names.setdefault(name.replace(" devices", ""), k)
        stage_names.setdefault(name.replace("—", "-").replace("  ", " "), k)
    # stage by full label first ("ready for sale", "l1/l2 repair")
    cat_words = {w for c in CATS.values() for w in c["words"]}
    # "passed from stress to cosmetic", "moved from L1/L2 to stress" → stage movements between two stages
    names_rx = "|".join(re.escape(n) for n in sorted(stage_names, key=len, reverse=True) if len(n) >= 2 and n not in cat_words)
    mv = re.search(r"\bfrom\s+(" + names_rx + r")\s+(?:stage\s+)?(?:to|into|in)\s+(" + names_rx + r")\b", rest)
    if mv:
        out["move"] = (stage_names[mv.group(1)], stage_names[mv.group(2)])
        rest = rest.replace(mv.group(0), " ")
    for name in sorted(stage_names, key=len, reverse=True):
        if name in cat_words:   # "sold", "rma" … are category words, not a stage filter
            continue
        if len(name) >= 3 and re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", rest):
            out["stage"] = stage_names[name]
            rest = rest.replace(name, " ")
            break
    tokens = re.findall(r"[a-z0-9][a-z0-9\-/._@]*", rest)
    keep = []
    for t in tokens:
        t2 = t.strip("._-/")
        if not t2:
            continue
        if t2 in special_single:
            out["special"] = out["special"] or special_single[t2]
            if t2 in ("kyc", "eway", "e-way", "ewaybill", "invoice", "photo", "photos", "cheque", "msme", "pan"):
                out.setdefault("doc_kinds", []).append(t2)
            continue
        if t2 in STATUS_WORDS and not re.search(r"\d", t2):
            out["status"] = STATUS_WORDS[t2]
            continue
        hitk = [k for k, c in CATS.items() if t2 in c["words"]]
        if not hitk and not re.search(r"\d", t2):
            cw = _close(t2, single)
            if cw:
                hitk = [k for k, c in CATS.items() if cw in c["words"]]
        if hitk:
            for k in hitk:
                scores[k] = scores.get(k, 0) + (1 if t2 in GENERIC_WORDS else 2)
            continue
        if t2 in STOP:
            continue
        keep.append(t2)
    # "invoice" alone: sales; with documents words: documents
    if out["special"] == "documents" and "sale" in scores and not keep:
        pass
    # makes (brand names) from data
    if out.get("group") or re.search(r"\b(top|last|latest|recent)\s+\d{1,2}\b", low):
        nums = re.findall(r"\b(?:top|last|latest|recent)\s+(\d{1,2})\b", low)
        keep = [t for t in keep if t not in nums]
    out["terms"] = keep
    out["tokens"] = keep
    allowed = [k for k in CATS if _perm(user, CATS[k]["mods"])]
    ranked = sorted((k for k in scores if k in allowed), key=lambda k: -scores[k])
    out["denied"] = sorted((k for k in scores if k not in allowed), key=lambda k: -scores[k])
    if ranked:
        top = scores[ranked[0]]
        out["cats"] = [k for k in ranked if scores[k] >= top - 0]
        # a specific list wins over the general one ("rma tags" → RMA, "dealer credit note" → dealer CN)
        for spec, gen in (("rma", "tag"), ("replacement", "tag"), ("creditnote", "return"), ("dealercn", "creditnote"),
                          ("partsgrn", "grn"), ("partsale", "sale"), ("partreq", "part"), ("partsrc", "part"),
                          ("partsrc", "sdeal"), ("spay", "contact"), ("receipt", "sale"), ("dquote", "dealer")):
            if spec in out["cats"] and gen in out["cats"]:
                out["cats"].remove(gen)
    if (out["stage"] is not None or out.get("grade") or out.get("dtype")) and not out["cats"] and "tag" in allowed:
        out["cats"] = ["tag"]
    if out.get("dtype") and out["cats"] and not set(out["cats"]) & {"tag", "rma", "replacement"}:
        # the question is about another list ("server ticket", "printer parts"): the word is a search word again
        if out["dtype"] != "Laptop":
            out["terms"] = out["terms"] + out["_dtype_word"].split()
            out["tokens"] = out["terms"]
        out["dtype"] = None
    if xspec:
        if "lowstock" in xspec:
            if "part" in allowed:
                out["cats"] = ["part"]
            else:
                out["cats"], out["denied"] = [], ["part"]
            out["spec"] = {"lowstock": xspec["lowstock"]}
        elif set(out["cats"]) <= {"tag", "rma", "replacement"} or out["cats"][:1] == ["tag"]:
            if not out["cats"]:
                out["assumed_tag"] = True
                if "tag" in allowed:
                    out["cats"] = ["tag"]
                else:
                    out["denied"] = ["tag"]
            out["cats"] = out["cats"][:1]
            if "_age" in xspec:      # "in Final QC more than 5 days" / "waiting …" = time in the stage; else since added
                k = "stagedays" if xspec.pop("_wait") or out["stage"] is not None else "agedays"
                xspec[k] = xspec.pop("_age")
            out["spec"] = xspec
        else:                       # about another list ("sales of 16gb laptops"): plain search words again
            out["terms"] = out["terms"] + [w for u in spec_used for w in re.findall(r"[a-z0-9]+", u)]
            out["tokens"] = out["terms"]
    m = re.search(r"\b(?:last|latest|recent|top)\s+(\d{1,2})\b", low)
    out["limit"] = min(int(m.group(1)), 25) if m else PAGE
    if out.get("move") and "stagemove" in allowed:
        out["cats"] = ["stagemove"]
    if out.get("for_sale") and out["stage"] is None:
        from models.device import DeviceStage
        out["stage"] = DeviceStage.ready_to_sale
        out["cats"] = [k for k in out["cats"] if k not in ("sale",)] or (["tag"] if "tag" in allowed else [])
    if out["stage"] is not None and out["cats"] and set(out["cats"]) <= {"sale", "dquote", "quote"} and "tag" in allowed:
        out["cats"] = ["tag"]   # a device stage ("in L1/L2", "ready for sale") is about tags
    return out


# ───────────────────────── queries ─────────────────────────
def _status_clause(c, status):
    if status is None:
        return None
    col = c.get("status")
    model = c["model"]
    if c["key"] == "user" and status in ("active", "inactive"):
        return model.status.is_(True) if status == "active" else model.status.isnot(True)
    if status in ("verified", "unverified") and "verified" in model.__table__.columns:
        return model.verified.is_(True) if status == "verified" else model.verified.isnot(True)
    if col is None:
        return None
    if status == "pending" and c["key"] == "partreq":
        return func.coalesce(col, "").notin_(["handed_over", "cancelled", "received"])
    if status == "pending" and c["key"] == "dquote":
        return and_(model.payment_status.isnot(None), model.payment_verified_at.is_(None))
    return func.lower(func.cast(col, String)).like(f"%{status}%")


def _text_clause(c, terms):
    cols = c.get("text") or []
    if not cols or not terms:
        return None
    S = String
    parts = []
    for t in terms:
        if len(t) > 4 and t.endswith("s") and not t.endswith("ss"):   # "bezels" finds "Bezel"
            t = t[:-2] if t.endswith("es") and len(t) > 5 and t[-3] in "sxz" else t[:-1]
        like = f"%{t}%"
        parts.append(or_(*[func.lower(func.cast(col, S)).like(like) for col in cols]))
    return and_(*parts)


async def _make_terms(db, terms):
    """Split brand names (HP, Dell, Lenovo …) out of free words."""
    if not terms:
        return None, terms
    from models.device import Device
    brands = await _brands(db)
    for t in terms:
        if t in brands:
            return brands[t], [x for x in terms if x != t]
    return None, terms


_BRANDS = {"at": None, "v": {}}


async def _brands(db, force=False):
    import time
    # 2026-12-13: rebuilt every 10 minutes by services/assistant_warmup.py
    # (force=True); a question keeps using the copy it has for up to an hour.
    if not force and _BRANDS["at"] and time.time() - _BRANDS["at"] < 3600:
        return _BRANDS["v"]
    from models.device import Device
    rows = (await db.execute(select(Device.brand).where(Device.brand.isnot(None)).distinct().limit(300))).scalars().all()
    v = {}
    for b in rows:
        if b and len(b.strip()) >= 2:
            v[b.strip().lower()] = b.strip()
    _BRANDS.update(at=time.time(), v=v)
    return v


def _hide(c, p):
    """What answers leave out unless the question asks for it (2026-12-08, Pankaj): scrapped /
    inactive tags, inactive users, dealers and accounts. Trashed / deleted rows are always
    out (each list's base filter)."""
    if p.get("include_all"):
        return []
    k, m = c["key"], c["model"]
    if k == "tag" and p.get("stage") is None:
        return [m.current_stage.notin_(["scrapped", "scrap_for_sale"]), m.is_active.isnot(False)]
    if k in ("rma", "replacement"):
        return [m.is_active.isnot(False)]
    if k == "user" and not p.get("status"):
        return [m.status.is_(True)]
    if k in ("dealer", "contact") and not p.get("status"):
        return [func.lower(func.coalesce(m.status, "active")) != "inactive"]
    return []


def _where(c, p, filters=None, use_terms=True):
    w = list(c["base"]() if c.get("base") else []) + _scope_w(c["key"]) + _hide(c, p)
    if p.get("date") and c.get("date") is not None:
        a, b = p["date"]
        w.append(c["date"] >= datetime.combine(a, datetime.min.time()))
        w.append(c["date"] < datetime.combine(b + timedelta(days=1), datetime.min.time()))
    sc = _status_clause(c, p.get("status"))
    if sc is not None:
        w.append(sc)
    if p.get("stage") is not None and c.get("stage") is not None:
        w.append(c["stage"] == p["stage"])
    if p.get("make") and c["key"] in ("tag", "rma", "replacement"):
        w.append(func.lower(c["model"].brand) == p["make"].lower())
    if p.get("grade") and c["key"] in ("tag", "rma", "replacement") and "grade" not in (filters or {}):
        w.append(c["model"].grade == p["grade"])
    if p.get("dtype") and c["key"] in ("tag", "rma", "replacement") and "dtype" not in (filters or {}):
        w.append(func.lower(c["model"].device_type) == p["dtype"].lower())
    for k, v in (filters or {}).items():
        if k in SPEC_KEYS:
            sp = _spec_clause(c, k, v) if v not in (None, "") else None
            if sp is not None:
                w.append(sp)
            continue
        if k == "people" and v:   # a person + their team: any of the list's owner columns
            ucols = (c.get("fk") or {}).get("user")
            if ucols is not None:
                ucols = ucols if isinstance(ucols, tuple) else (ucols,)
                names = {x.strip().lower() for x in re.split(r"[,|]", str(v)) if x.strip()}
                ors = []
                for cc in ucols:
                    try:
                        pt = cc.type.python_type
                    except NotImplementedError:
                        pt = str
                    if pt is not uuid.UUID:
                        ors.append(func.lower(func.cast(cc, String)).in_(names))
                w.append(or_(*ors) if ors else False)
            continue
        col = (c.get("fk") or {}).get(k)
        if col is None or v in (None, "") or k.startswith("_"):
            continue
        if k == "user" and v != "__none__":
            cols = col if isinstance(col, tuple) else (col,)
            names = {str(v).lower()} | ({str(filters["_fname"]).lower()} if filters.get("_fname") else set())
            ors = []
            for cc in cols:
                try:
                    pt = cc.type.python_type
                except NotImplementedError:
                    pt = str
                if pt is uuid.UUID:
                    if filters.get("_uid"):
                        try:
                            ors.append(cc == uuid.UUID(str(filters["_uid"])))
                        except ValueError:
                            pass
                else:
                    ors.append(func.lower(func.cast(cc, String)).in_(names))
            w.append(or_(*ors) if ors else False)
            continue
        if isinstance(col, tuple):
            col = col[0]
        if k == "active":   # live stock: not sold / scrapped / still at GRN
            w.append(col.notin_(["sold", "scrapped", "grn"]))
            continue
        if k == "from" and hasattr(col.type, "enums"):
            from models.device import DeviceStage
            try:
                w.append(col == DeviceStage(v))
            except ValueError:
                pass
            continue
        if k == "paydue":   # dealer quotation: payment asked, not verified yet
            w.append(and_(col.is_(None), c["model"].payment_status.isnot(None)))
        elif v == "__pos__":
            w.append(col > 0)
        elif v == "__none__":
            w.append(or_(col.is_(None), func.cast(col, String) == ""))
        elif k in ("kyc", "verified"):
            w.append(col.is_(True) if str(v) in ("1", "true", "yes") else col.isnot(True))
        elif k == "stage" and hasattr(col.type, "enums"):
            from models.device import DeviceStage
            try:
                w.append(col == DeviceStage(v))
            except ValueError:
                w.append(func.cast(col, String) == v)
        else:
            try:
                pt = col.type.python_type
            except NotImplementedError:
                pt = str
            if pt is uuid.UUID:
                try:
                    v = uuid.UUID(str(v))
                except ValueError:
                    continue
            elif pt is int:
                try:
                    v = int(v)
                except ValueError:
                    continue
            w.append(col == v)
    if use_terms:
        tc = _text_clause(c, p.get("terms"))
        if tc is not None:
            w.append(tc)
    return w


async def list_cat(db, user, key, p, filters=None, offset=0, limit=PAGE, use_terms=True):
    c = CATS[key]
    model = c["model"]
    w = _where(c, p, filters, use_terms)
    total = (await db.execute(select(func.count()).select_from(model).where(*w))).scalar() or 0
    rows = (await db.execute(select(model).where(*w).order_by(_order(c, filters), model.id.desc())
                             .offset(offset).limit(limit))).scalars().all()
    items = [item(key, o) for o in rows]
    if rows and key == "tag" and _old_first(filters):      # how old each one is
        Device, today = model, app_now().date()
        since = dict((await db.execute(select(Device.id, _spec_expr("since") if filters.get("stagedays") else Device.created_at)
                                       .where(Device.id.in_([o.id for o in rows])))).all())
        for o, it in zip(rows, items):
            at = since.get(o.id)
            if at:
                it["sub"] += f" · {'in stage' if filters.get('stagedays') else 'added'} {d(at)} ({(today - at.date()).days} days)"
    if c.get("enrich") and rows:
        await c["enrich"](db, rows, items)
    return total, items


def item(key, o):
    c = CATS[key]
    label, sub, badge = c["row"](o)
    okey = c.get("open_as", key)
    return {"label": str(label or "—"), "sub": str(sub or ""), "badge": str(badge or ""),
            "ref": None if c.get("no_open") else f"{okey}:{o.id}", "url": c["url"](o)}


async def id_lookup(db, user, tokens):
    """Exact (then starts-with) match of number-like words on every ID column."""
    S = String
    hits = []
    seen = set()
    cand = [t for t in tokens if (re.search(r"\d", t) and len(t) >= 3) or re.match(r"^[a-z]{2,6}[-/]\w+", t)]
    if not cand:
        return hits
    for exact in (True, False):
        for k, c in CATS.items():
            if not c.get("ids") or not _perm(user, c["mods"]) or c.get("open_as"):
                continue
            model = c["model"]
            conds = []
            for t in cand:
                for col in c["ids"]:
                    lc = func.lower(func.trim(func.cast(col, S)))
                    conds.append(lc == t if exact else (lc.like(f"{t}%") if len(t) >= 4 else None))
            conds = [x for x in conds if x is not None]
            if not conds:
                continue
            base = (c["base"]() if c.get("base") else []) + _scope_w(k)
            rows = (await db.execute(select(model).where(or_(*conds), *base).limit(PAGE))).scalars().all()
            for o in rows:
                if (k, o.id) not in seen:
                    seen.add((k, o.id))
                    hits.append((k, o))
        if hits:
            break
    return hits


# ───────────────────────── answers ─────────────────────────
def help_reply(user):
    build()
    ok = [c["label"] for k, c in CATS.items() if _perm(user, c["mods"]) and not c.get("open_as")]
    chips = ["Team productivity today", "Pending approvals", "Sales today", "Tags in Ready for Sale", "Quotations this week",
             "Part requests pending", "KYC documents", "Export sales last month"]
    return {"text": "Ask me anything about your data — tags, sales, deals, documents, an ID (lot, quote, PO, SO, CN, GRN, "
                    "ticket…), a name, or a sentence that has a key word from above. Click any suggested item to go deeper.",
            "cards": [{"title": "I can look up", "icon": "bi-stars", "items": [], "tags": ok}], "chips": chips}


SPLIT_RX = re.compile(r"\s*(?:\?|;|\band also\b|\balso\b|\band\s+(?=(?:how|howmany|what|which|who|when|where|show|list|give|tell|is|are|did|does)\b)"
                      r"|,\s*(?=(?:how|howmany|what|which|who|when|where|is|are|did|does)\b))\s*", re.I)


def _split_questions(text, user):
    """"how many returns and how many replacements" → two questions. A part that only
    asks more about the same thing ("what is the invoice number", "how many") stays with the first."""
    parts = [x.strip(" ,.") for x in SPLIT_RX.split(text or "") if x and x.strip(" ,.")]
    if len(parts) < 2:
        return [text]
    out = []
    for part in parts:
        if not out:
            out.append(part)
            continue
        q = parse(part, user)
        first = parse(out[0], user)
        own = (q["terms"] or q["date"] or q["status"] or q["stage"] is not None or q.get("move") or q.get("deal_stage")
               or q.get("group") or q["special"] in ("approvals", "payments", "productivity")
               or (q["cats"] and not set(q["cats"]) <= set(first["cats"]))
               or re.search(r"\d{3,}", part))
        if own:
            out.append(part)
        else:
            out[-1] = out[-1] + " " + part
    return out


async def ask(db, user, text="", cat_key="", filters=None, offset=0):
    """Main entry. Several questions in one sentence are answered one by one."""
    if cat_key or not (text or "").strip():
        return await _ask_one(db, user, text, cat_key, filters, offset)
    parts = _split_questions(text, user)
    if len(parts) == 1:
        return await _ask_one(db, user, parts[0])
    texts, cards, links, detail = [], [], [], None
    for part in parts[:4]:
        r = await _ask_one(db, user, part)
        texts.append(f"• {part[:1].upper() + part[1:]} → {r.get('text') or ''}".rstrip(" →"))
        if r.get("detail") and not detail:
            detail = r["detail"]
        elif r.get("detail"):
            dt = r["detail"]
            cards.append({"title": f"{dt['kind']}: {dt['title']}", "icon": dt["icon"],
                          "items": [{"label": a, "sub": "", "badge": b} for a, b in dt["facts"][:8]]})
        cards += r.get("cards") or []
        links += r.get("links") or []
    return {"text": "\n".join(texts), "detail": detail, "cards": cards, "links": links[:4]}


async def _ask_one(db, user, text="", cat_key="", filters=None, offset=0):
    """One question: a sentence, or a structured follow-up (cat + filters + offset)."""
    build()
    filters = filters or {}
    if cat_key:   # follow-up: "show more" / related list
        if cat_key not in CATS or not _perm(user, CATS[cat_key]["mods"]):
            return {"text": DENY, "deny": True}
        if filters.get("user") == user.username:   # "my …" follow-up / show more
            filters.update(_uid=str(user.id), _fname=user.full_name or "")
        keep = {k: v for k, v in filters.items() if not k.startswith("_")}
        p = {"terms": [t for t in (filters.pop("q", "") or "").lower().split() if t],
             "status": filters.pop("status", None) or None, "date": None, "stage": None,
             "make": filters.pop("make", None) or None, "include_all": filters.pop("all", None) == "1"}
        a, b = filters.pop("date_from", None), filters.pop("date_to", None)
        try:
            if a or b:
                p["date"] = (date.fromisoformat(a) if a else date(2000, 1, 1), date.fromisoformat(b) if b else app_now().date())
        except ValueError:
            pass
        total, items = await list_cat(db, user, cat_key, p, filters, offset)
        c = CATS[cat_key]
        more = {"cat": cat_key, "filters": keep, "offset": offset + PAGE} if offset + PAGE < total else None
        fk_only = {k: v for k, v in filters.items() if k in (c.get("fk") or {}) or k in SPEC_KEYS}
        return {"text": f"{c['label']}: {total:,} found." if total else f"No {c['label'].lower()} found.",
                "cards": [{"title": c["label"], "icon": c["icon"], "total": total, "items": items, "more": more,
                           "from": offset + 1, "table": {"cat": cat_key, "filters": keep,
                                                         "dl": can_export(user, EXPORT_ALIAS.get(cat_key, cat_key))} if total else None}], "links": _download_links(user, [cat_key], p, fk_only) if total else []}
    raw = (text or "").strip()
    if not raw:
        return help_reply(user)
    p = parse(raw, user)
    if p["special"] == "help" and not p["cats"] and not p["terms"]:
        return help_reply(user)
    make, p["terms"] = await _make_terms(db, p["terms"])
    p["make"] = make
    if p["make"] and not p["cats"] and _perm(user, CATS["tag"]["mods"]):
        p["cats"] = ["tag"]
    if p["denied"] and not p["cats"] and not p["special"]:
        names = ", ".join(dict.fromkeys(CATS[k]["label"] for k in p["denied"][:3]))
        return {"text": f"{DENY} ({names})", "deny": True}
    if p["intent"] == "export":
        return export_form(user, p)
    if p.get("deal_stage"):
        return await deal_stage(db, user, p)
    if p["special"] == "payments" and not p["cats"]:
        return await payments(db, user, p)
    if p["special"] == "payments":   # "outstanding dealers", "payment due quotations" → payment filter on those lists
        PAYF = {"dealer": {"outstanding": "__pos__"}, "contact": {"outstanding": "__pos__"}, "po": {"paystatus": "pending"},
                "quote": {"paystatus": "pending"}, "spay": {"verified": "0"}, "receipt": {"verified": "0"}}
        if any(k in PAYF or k == "dquote" for k in p["cats"]):
            p["_filters"] = dict(p.get("_filters") or {}, **{k2: v2 for k in p["cats"] for k2, v2 in PAYF.get(k, {}).items()})
            if "dquote" in p["cats"]:
                p["_filters"]["paydue"] = "1"
            if p.get("status") in ("due", "pending", "paid", "unpaid"):
                p["status"] = None
    if p["special"] == "approvals":
        return await approvals(db, user, p)
    if p["special"] == "productivity":
        return await productivity(db, user, p)
    if p.get("mine") and re.search(r"\bmy\s+(items|stuff|things|work|records|everything|data|all|list|tasks|pending)\b", p["raw"].lower()) \
            and set(p["cats"]) <= {"tag"} and not p["terms"]:
        p["cats"] = []
    if p.get("mine") and not p["cats"] and not p["special"] and not p["terms"]:   # "my items", "show my stuff"
        return await my_overview(db, user)
    if p.get("mine"):   # "my sales", "my work ids" → the signed-in user's own records
        p["_filters"] = {"user": user.username, "_uid": str(user.id), "_fname": user.full_name or ""}
        mine_ok = [k for k in p["cats"] if "user" in (CATS[k].get("fk") or {})]
        if p["cats"] and not mine_ok:
            p["_filters"] = {}
        elif mine_ok:
            p["cats"] = mine_ok
    if p["special"] == "documents":
        return await documents(db, user, p)
    extra = dict(p.get("_filters") or {})
    ppl = _PEOPLE.get()
    if ppl and not p.get("mine"):
        extra["people"], extra["_plabel"] = ppl["people"], ppl["label"]
    if p.get("spec"):
        extra.update(p["spec"])
        if "tag" in p["cats"] and p["stage"] is None and not p.get("include_all") and _old_first(p["spec"]):
            extra["active"] = "1"      # old stock = still with us
    if ((p.get("spec") or {}).get("zone") or p.get("group") == "zone") and "tag" in p["cats"] and p["stage"] is None and not p.get("include_all"):
        extra["active"] = "1"          # a sold tag is in no zone
    if p.get("available"):   # "available / in stock": spare parts with stock, live tags
        if not p["cats"]:
            p["cats"] = [k for k in ("part", "tag") if _perm(user, CATS[k]["mods"])]
        if "part" in p["cats"]:
            extra["stock"] = "__pos__"
        if "tag" in p["cats"] and p["stage"] is None:
            extra["active"] = "1"
    if p.get("move"):
        extra["from"], extra["stage"] = ev(p["move"][0]), ev(p["move"][1])
        p["stage"] = None
    if "block" in p["cats"] and not p.get("status"):
        extra["bstatus"] = "blocked"
    p["_filters"] = extra
    if p.get("group"):
        dim = p["group"]
        if not p.get("date") and re.search(r"\b(recent|recently|latest|lately)\b", p["raw"].lower()):
            today = app_now().date()
            p["date"] = (today - timedelta(days=29), today)   # "recent" = last 30 days
        cats = p["cats"] or [k for k in ("sale", "tag", "workorder", "partreq", "return", "dquote", "sdeal", "cdeal", "lot",
                                         "contact", "dealer", "ticket") if _perm(user, CATS[k]["mods"]) and dim in dims_for(k)][:1]
        cards, notes, shown = [], [], []
        for k in cats[:2]:
            card, err = await aggregate(db, user, p, k, dim)
            if card:
                cards.append(card)
                shown.append(k)
            elif err:
                notes.append(err)
        if cards:
            bits = _bits(p)
            return {"text": f"{cards[0]['title']}" + (f" — {bits}" if bits else "") + ". Click a row to see those items.",
                    "cards": cards, "links": _download_links(user, shown, p)}
        if notes:
            return {"text": " ".join(notes)}
    # IDs typed (tag, LOT-12, QTN-0042 …) → open directly when only one matches
    hits = await id_lookup(db, user, p["tokens"])
    if hits:
        if p["cats"]:
            focused = [h for h in hits if h[0] in p["cats"] or CATS[h[0]].get("open_as") in p["cats"]]
            hits = focused or hits
        if len(hits) == 1 and p["intent"] != "count":
            k, o = hits[0]
            det = await open_ref(db, user, f"{k}:{o.id}")
            det["text"] = f"Here is {item(k, o)['label']}:"
            return det
        cards = {}
        for k, o in hits:
            cards.setdefault(k, []).append(item(k, o))
        return {"text": f"Found {len(hits)} match{'es' if len(hits) > 1 else ''} — pick one:",
                "cards": [{"title": CATS[k]["label"], "icon": CATS[k]["icon"], "items": v} for k, v in cards.items()]}
    if not p["cats"]:
        if not p["terms"] and not p["date"] and not p["status"]:
            return help_reply(user)
        return await global_search(db, user, p)
    cards = []
    lim = p.get("limit", PAGE)
    for k in p["cats"][:3]:
        total, items = await list_cat(db, user, k, p, filters=p.get("_filters"), limit=lim)
        if not total and p["terms"]:
            continue
        c = CATS[k]
        more = None
        if total > lim:
            more = {"cat": k, "filters": dict(_carry(p), **_pub(p.get("_filters"))), "offset": lim}
        cards.append({"title": c["label"], "icon": c["icon"], "total": total, "items": items, "more": more,
                      "table": table_ref(k, p, user) if total else None})
    if p.get("spec") and (not cards or not any(c.get("total") for c in cards)) and not p["terms"]:
        return {"text": f"No {CATS[p['cats'][0]]['label'].lower()} — {_bits(p)}.", "zero": True, "chips": ["Help"]}
    if not cards and p["terms"] and (p.get("spec") or p["date"] or p["status"] or p["stage"] is not None or p["make"]):
        # words didn't match anything, but the question has real filters: answer without the words
        ignored = " ".join(p["terms"])
        p = dict(p, terms=[])
        for k in p["cats"][:3]:
            total, items = await list_cat(db, user, k, p, filters=p.get("_filters"), limit=lim)
            c = CATS[k]
            more = {"cat": k, "filters": dict(_carry(p), **_pub(p.get("_filters"))), "offset": lim} if total > lim else None
            cards.append({"title": c["label"], "icon": c["icon"], "total": total, "items": items, "more": more,
                          "table": table_ref(k, p, user) if total else None})
        p["ignored"] = ignored
    if (not cards or all(not c.get("total") for c in cards)) and p["cats"]:
        rel = await related(db, user, p)
        if rel:
            return rel
    if not cards and p["terms"]:
        return await global_search(db, user, p)
    if not cards:
        return {"text": "Nothing found for that.", "chips": ["Help"]}
    bits = []
    if p["date"]:
        a, b = p["date"]
        bits.append(d(a) if a == b else f"{d(a)} to {d(b)}")
    if p["status"]:
        bits.append(p["status"])
    if p["stage"] is not None:
        bits.append(stage_label(p["stage"]))
    if p["make"]:
        bits.append(p["make"])
    if p.get("grade"):
        bits.append(f"Grade {p['grade']}")
    if p.get("dtype"):
        bits.append(p["dtype"])
    bits += _spec_bits(p.get("spec"))
    if p["terms"]:
        bits.append("“" + " ".join(p["terms"]) + "”")
    head = ", ".join(f"{c['title']}: {c['total']:,}" for c in cards)
    if p.get("ignored"):
        head = f"(no match for “{p['ignored']}”, so showing all) " + head
    text = (head + (" — " + " · ".join(bits) if bits else "") + ("" if p["intent"] == "count" else
                                                                  ". Oldest first; click one to go deeper." if _old_first(p.get("spec")) else
                                                                  ". Lowest first; click one to go deeper." if (p.get("spec") or {}).get("lowstock") else
                                                                  ". Most recent first; click one to go deeper."))
    if cards and cards[0]["title"] == CATS["sale"]["label"] and cards[0].get("total") and p["terms"]:
        Sale = CATS["sale"]["model"]
        last = (await db.execute(select(Sale).where(*_where(CATS["sale"], p, p.get("_filters")))
                                 .order_by(Sale.sold_at.desc().nullslast()).limit(1))).scalars().first()
        if last:   # "when did we sell to X, invoice, sales person" → the latest one in a line
            text += (f" Latest: {d(last.sold_at)} to {last.customer_name or '—'}"
                     + (f" · Invoice {last.invoice_no}" if last.invoice_no else "")
                     + (f" · Sales person {last.sales_person or last.sold_by}" if (last.sales_person or last.sold_by) else "") + ".")
    keys = [k for k in p["cats"][:3] if any(c["title"] == CATS[k]["label"] and c.get("total") for c in cards)]
    chips = []
    if keys:
        dd = [x for x in ("customer", "stage", "make", "person", "day") if keys and x in dims_for(keys[0])][:2]
        chips = [f"{CATS[keys[0]]['label']} by {x}" + (" " + " ".join(p["terms"]) if p["terms"] else "") +
                 (f" {_date_words(p)}" if p.get("date") else "") for x in dd]
    out = {"text": text, "cards": cards, "chips": chips, "links": _download_links(user, keys, p)}
    if p.get("show_all"):   # "view all my deals" → open the full list window straight away
        first = next((c for c in cards if c.get("table")), None)
        if first:
            out["open_table"] = {"t": first["table"], "title": first["title"]}
    return out


def _bits(p):
    bits = []
    if p.get("date"):
        a, b = p["date"]
        bits.append(d(a) if a == b else f"{d(a)} to {d(b)}")
    if p.get("status"):
        bits.append(p["status"])
    if p.get("stage") is not None:
        bits.append(stage_label(p["stage"]))
    if p.get("make"):
        bits.append(p["make"])
    if p.get("grade"):
        bits.append(f"Grade {p['grade']}")
    if p.get("dtype"):
        bits.append(p["dtype"])
    bits += _spec_bits(p.get("spec"))
    if p.get("terms"):
        bits.append("“" + " ".join(p["terms"]) + "”")
    f = p.get("_filters") or {}
    if f.get("user"):
        bits.append("mine")
    if f.get("people"):
        bits.append(f.get("_plabel") or "selected team")
    labels = {"outstanding": "with outstanding", "stock": "in stock", "active": "live stock", "paystatus": "payment pending",
              "paydue": "payment due", "kyc": "KYC not verified", "verified": "not verified"}
    bits += [lab for k, lab in labels.items() if k in f]
    return " · ".join(bits)


def _date_words(p):
    a, b = p["date"]
    return a.strftime("%d-%m-%Y") if a == b else f"{a:%d-%m-%Y} to {b:%d-%m-%Y}"


def _download_links(user, keys, p, filters=None):
    """Direct "Download CSV" buttons for the lists in an answer, same filters."""
    from urllib.parse import urlencode
    out = []
    for k in keys:
        ek = EXPORT_ALIAS.get(k, k)
        if not can_export(user, ek):
            continue
        f = dict(_carry(p), **(filters or p.get("_filters") or {}))
        f.pop("offset", None)
        mine = bool(f.get("user")) and f.get("user") == getattr(user, "username", None)
        for x in ("_uid", "_fname"):
            f.pop(x, None)
        out.append({"name": f"Download {'my ' if mine else ''}{CATS[ek]['label']} (CSV)", "url": "/assistant/export?" + urlencode(dict(f, cat=ek)),
                    "download": True})
    return out[:2]


def _carry(p):
    """The question's filters, for "show more" follow-ups."""
    f = {}
    if p.get("terms"):
        f["q"] = " ".join(p["terms"])
    if p.get("status"):
        f["status"] = p["status"]
    if p.get("date"):
        f["date_from"], f["date_to"] = p["date"][0].isoformat(), p["date"][1].isoformat()
    if p.get("stage") is not None:
        f["stage"] = ev(p["stage"])
    if p.get("make"):
        f["make"] = p["make"]
    if p.get("grade"):
        f["grade"] = p["grade"]
    if p.get("dtype"):
        f["dtype"] = p["dtype"]
    if p.get("include_all"):
        f["all"] = "1"
    return f


async def global_search(db, user, p):
    cards = []
    for k in ("tag", "lot", "sale", "contact", "dealer", "sdeal", "cdeal", "dquote", "quote", "po", "so", "user",
              "part", "ticket", "grn", "return"):
        c = CATS[k]
        if not _perm(user, c["mods"]):
            continue
        q = dict(p, cats=[k], status=None, stage=None) if not c.get("status") else dict(p, stage=None)
        total, items = await list_cat(db, user, k, q, limit=3)
        if total:
            more = {"cat": k, "filters": {"q": " ".join(p["terms"])}, "offset": 3} if total > 3 else None
            cards.append({"title": c["label"], "icon": c["icon"], "total": total, "items": items, "more": more,
                          "table": {"cat": k, "filters": {"q": " ".join(p["terms"])}, "dl": can_export(user, EXPORT_ALIAS.get(k, k))}})
        if len(cards) >= 6:
            break
    pages = pages_for(user, p["terms"])
    if pages:
        cards.insert(0, {"title": "Pages", "icon": "bi-window", "items": pages})
    if not cards:
        sug = ["Help", "Pending approvals", "Sales today"]
        return {"text": f"I couldn't find anything for “{' '.join(p['terms']) or p['raw']}”. Try a tag number, an ID, "
                        "a customer / vendor name, or words like sales, lots, quotations, returns.", "chips": sug}
    return {"text": f"Matches for “{' '.join(p['terms'])}” across the app:", "cards": cards}


async def productivity(db, user, p):
    """Team productivity for a day / range: Work IDs per engineer (done / open)
    and stage moves per person, with a link to the Team Productivity page."""
    from sqlalchemy import Integer
    M = _models()
    today = app_now().date()
    a, b = p.get("date") or (today, today)
    lo = datetime.combine(a, datetime.min.time())
    hi = datetime.combine(b + timedelta(days=1), datetime.min.time())
    span = d(a) if a == b else f"{d(a)} to {d(b)}"
    f_dates = {"date_from": a.isoformat(), "date_to": b.isoformat()}
    cards, links = [], []
    terms = [t for t in p.get("terms") or [] if t not in ("team", "engineer", "engineers", "person", "people")]
    summary = f"Work done {span}:"
    if _perm(user, ("workid_status",)):
        WO = M["WorkOrder"]
        w = [WO.assigned_at >= lo, WO.assigned_at < hi] + _scope_w("workorder")
        if terms:
            w.append(and_(*[or_(func.lower(func.coalesce(WO.assigned_name, "")).like(f"%{t}%"),
                                func.lower(func.coalesce(WO.assigned_username, "")).like(f"%{t}%")) for t in terms]))
        done = func.sum(func.cast(WO.status == "completed", Integer))
        rows = (await db.execute(select(WO.assigned_username, func.max(WO.assigned_name), func.count(), done)
                                 .where(*w).group_by(WO.assigned_username).order_by(func.count().desc()))).all()
        tot = sum(r[2] for r in rows)
        dn = sum(int(r[3] or 0) for r in rows)
        cards.append({"title": f"Work IDs by engineer — {span}", "icon": "bi-person-workspace", "total": tot, "items": [
            {"label": (nm or un or "Unassigned"), "sub": f"{int(x or 0):,} completed · {n - int(x or 0):,} open",
             "badge": f"{n:,} Work ID{'' if n == 1 else 's'}", "ask": {"cat": "workorder", "filters": dict(f_dates, user=un or "__none__"), "offset": 0}}
            for un, nm, n, x in rows[:12]]})
        by_stage = (await db.execute(select(WO.stage, func.count(), done).where(*w).group_by(WO.stage))).all()
        cards.append({"title": "By stage", "icon": "bi-diagram-3", "items": [
            {"label": (st or "—").upper(), "sub": f"{int(x or 0):,} completed", "badge": f"{n:,}",
             "ask": {"cat": "workorder", "filters": dict(f_dates, stage=st or "__none__"), "offset": 0}} for st, n, x in by_stage]})
        summary = (f"Team productivity {span}: {tot:,} Work IDs assigned, {dn:,} completed"
                   f" ({(dn * 100 // tot) if tot else 0}%).")
        links.append({"name": "Open Team Productivity", "url": f"/workid-status?work_from={a.isoformat()}&work_to={b.isoformat()}"})
    if _perm(user, CATS["stagemove"]["mods"]):
        SM = M["StageMovement"]
        w = [SM.moved_at >= lo, SM.moved_at < hi]
        if terms:
            w.append(and_(*[func.lower(func.coalesce(SM.moved_by, "")).like(f"%{t}%") for t in terms]))
        rows = (await db.execute(select(SM.moved_by, func.count()).where(*w).group_by(SM.moved_by)
                                 .order_by(func.count().desc()).limit(12))).all()
        cards.append({"title": f"Stage moves by person — {span}", "icon": "bi-signpost-split",
                      "total": sum(r[1] for r in rows), "items": [
                          {"label": u or "—", "sub": "", "badge": f"{n:,} move{'' if n == 1 else 's'}",
                           "ask": {"cat": "stagemove", "filters": dict(f_dates, user=u or "__none__"), "offset": 0}}
                          for u, n in rows]})
    if not cards:
        return {"text": DENY, "deny": True}
    cards = [c for c in cards if c["items"]]
    if not cards:
        return {"text": f"No work recorded {span}.", "links": links}
    return {"text": summary + " Click a person to see their items.", "cards": cards, "links": links}


def pages_for(user, terms):
    """Sidebar pages whose name matches the words (for unknown questions)."""
    if not terms:
        return []
    from services.sidebar_layout import parse as sb_parse
    from models.role_permissions import has_perm, get_cached_sidebar_label
    role = role_of(user)
    out, seen = [], set()
    for nid, n in sb_parse().items():
        if not nid.startswith("/") or not n.get("key") or nid in seen:
            continue
        lab = get_cached_sidebar_label(n["key"], n["label"]) or n["label"]
        hay = (lab + " " + n["label"] + " " + n["key"].replace("_", " ")).lower()
        words = re.findall(r"[a-z0-9]+", hay)
        if all(t in hay or _close(t, words, 0.82) for t in terms) and (role == "admin" or has_perm(role, n["key"], "enable")):
            seen.add(nid)
            out.append({"label": lab, "sub": nid, "badge": "Page", "ref": None, "url": nid})
    return out[:5]


async def related(db, user, p):
    """Nothing matched: loosen one filter at a time (words, status, stage, make, date, mine)
    and show what's there, so the answer is never empty (2026-12-08)."""
    what = _bits(p) or "that"
    mine = (p.get("_filters") or {}).get("user") == getattr(user, "username", None)
    tries = [("terms", "without the words"), ("status", "any status"), ("stage", "any stage"), ("make", "any make"),
             ("date", "any date"), ("_filters", "all records")]
    for key, lab in tries:
        if not p.get(key) and not (key == "stage" and p.get("stage") is not None):
            continue
        if key == "_filters" and (p.get("_filters") or {}).get("user"):
            continue   # "my …" stays mine
        q = dict(p, **{key: ([] if key == "terms" else ({} if key == "_filters" else None))})
        cards = []
        for k in p["cats"][:2]:
            total, items = await list_cat(db, user, k, q, filters=q.get("_filters"), limit=PAGE)
            if total:
                more = {"cat": k, "filters": dict(_carry(q), **(q.get("_filters") or {})), "offset": PAGE} if total > PAGE else None
                cards.append({"title": f"{CATS[k]['label']} — {lab}", "icon": CATS[k]["icon"], "total": total,
                              "items": items, "more": more, "table": table_ref(k, q, user)})
        if cards and key != "terms" and not p.get("ignored"):
            # The question was understood and the honest answer is zero ("sales today" on a day
            # with no sales) — say so plainly; it is not a failed question (2026-12-11, Pankaj).
            labs = " / ".join(CATS[k]["label"].lower() for k in p["cats"][:2])
            w2 = what
            if p.get("date") and p["date"][0] == p["date"][1] == app_now().date():
                w2 = what.replace(d(p["date"][0]), "today", 1)
            head = f"No {labs} today" + w2[5:] if w2.startswith("today") else f"No {labs} for {w2}"
            return {"text": f"{head}. Here's related data ({lab}):", "cards": cards, "zero": True,
                    "links": _download_links(user, [p["cats"][0]], q)}
        if cards:
            if p.get("ignored"):   # the words matched nothing either: say so, and it stays a miss
                what = f"{what} · “{p['ignored']}”" if what != "that" else f"“{p['ignored']}”"
            return {"text": f"Nothing found for {what}. Here's related data ({lab}):", "cards": cards,
                    "links": _download_links(user, [p["cats"][0]], q)}
    if mine:   # "my …" found nothing: show what this user does have, never other people's records
        return await my_overview(db, user, f"You have no {' / '.join(CATS[k]['label'].lower() for k in p['cats'][:2])}"
                                           + (f" for {_bits(dict(p, _filters={}))}" if _bits(dict(p, _filters={})) else "") + ".")
    sc = _SCOPE.get()
    if sc is not None and any(k in SCOPED for k in p["cats"]):   # limited to own / team: say so, don't show others'
        labs = " / ".join(CATS[k]["label"].lower() for k in p["cats"][:2])
        return {"text": f"No {labs} found for you{' or your team' if sc.get('team') else ''}"
                        + (f" ({what})" if what != "that" else "") + "."}
    for k in p["cats"][:1]:
        dim = next((x for x in ("stage", "person", "customer", "category") if x in dims_for(k)), None)
        if dim:
            card, _e = await aggregate(db, user, dict(p, terms=[], status=None, stage=None, date=None, _filters={}), k, dim)
            if card and card["items"]:
                return {"text": f"Nothing found for {what}. Here's the overall picture:", "cards": [card]}
    return None


async def my_overview(db, user, lead=""):
    """Counts of everything assigned to / created by the signed-in user, each clickable."""
    f = {"user": user.username, "_uid": str(user.id), "_fname": user.full_name or ""}
    base = {"terms": [], "date": None, "status": None, "stage": None}
    items = []
    for k, c in CATS.items():
        if k in ("stagemove", "user", "rma", "replacement", "creditnote") or "user" not in (c.get("fk") or {}) \
                or not _perm(user, c["mods"]):
            continue
        try:
            n = (await db.execute(select(func.count()).select_from(c["model"]).where(*_where(c, base, f)))).scalar() or 0
        except Exception:
            await db.rollback()
            continue
        if n:
            items.append({"label": f"My {c['label'].lower()}", "sub": "", "badge": f"{n:,}",
                          "ask": {"cat": k, "filters": {"user": user.username}, "offset": 0}})
    if not items:
        return {"text": (lead + " ").strip() + " Nothing is assigned to you or created by you yet."}
    return {"text": (lead + " Here's what is yours:").strip(), "cards": [{"title": "My items", "icon": "bi-person-check", "items": items}]}


async def payments(db, user, p):
    """Pending payments across the app: dues, unverified payments, outstanding."""
    M = _models()
    crm = M["crm"]

    async def one(model, *w, amount=None):
        cols = [func.count()] + ([func.sum(amount)] if amount is not None else [])
        r = (await db.execute(select(*cols).select_from(model).where(*w, *_scope_model(model)))).one()
        return r[0] or 0, (r[1] if amount is not None else None)
    rows = []
    if _perm(user, CATS["dquote"]["mods"]):
        DQ = M["DealerQuotation"]
        n, a = await one(DQ, DQ.payment_status.isnot(None), DQ.payment_verified_at.is_(None), amount=DQ.total_price)
        rows.append(("Dealer quotations — payment due", "dquote", {"paydue": "1"}, n, a))
    if _perm(user, CATS["po"]["mods"]):
        PO = crm.CRMPurchaseOrder
        n, a = await one(PO, PO.payment_status == "pending", amount=PO.total_amount)
        rows.append(("Purchase orders — payment pending", "po", {"paystatus": "pending"}, n, a))
    if _perm(user, CATS["quote"]["mods"]):
        Q = crm.CRMQuote
        n, a = await one(Q, Q.payment_status == "pending", amount=Q.total_amount)
        rows.append(("Quotes — payment pending", "quote", {"paystatus": "pending"}, n, a))
    if _perm(user, CATS["spay"]["mods"]):
        SP = crm.SupplierPayment
        n, a = await one(SP, SP.verified.isnot(True), amount=SP.amount)
        rows.append(("Supplier payments — not verified", "spay", {"verified": "0"}, n, a))
    if _perm(user, CATS["receipt"]["mods"]):
        CR = crm.CustomerReceipt
        n, a = await one(CR, CR.verified.isnot(True), amount=CR.amount)
        rows.append(("Customer receipts — not verified", "receipt", {"verified": "0"}, n, a))
    if _perm(user, CATS["dealer"]["mods"]):
        Dl = M["Dealer"]
        n, a = await one(Dl, Dl.outstanding_amount > 0, Dl.trashed_at.is_(None), amount=Dl.outstanding_amount)
        rows.append(("Dealers with outstanding", "dealer", {"outstanding": "__pos__"}, n, a))
    if _perm(user, CATS["contact"]["mods"]):
        C = crm.CRMContact
        n, a = await one(C, C.outstanding > 0, C.is_trashed.isnot(True), amount=C.outstanding)
        rows.append(("Accounts with outstanding", "contact", {"outstanding": "__pos__"}, n, a))
    if _perm(user, CATS["sale"]["mods"]):
        Sale = M["Sale"]
        n, a = await one(Sale, func.lower(func.coalesce(Sale.payment_mode, "")).in_(["credit", "pending", "due"]), amount=Sale.sale_price)
        if n:
            rows.append(("Sales on credit", "sale", {"q": "credit"}, n, a))
    items = [{"label": t, "sub": money(a) if a else "", "badge": f"{n:,}", "ask": {"cat": k, "filters": f, "offset": 0}}
             for t, k, f, n, a in rows if n]
    if not rows:
        return {"text": DENY, "deny": True}
    if not items:
        return {"text": "No pending payments right now. 🎉"}
    return {"text": "Pending payments — click a line to see the items.",
            "cards": [{"title": "Payments pending / to verify", "icon": "bi-cash-coin", "items": items}]}


async def deal_stage(db, user, p):
    """Deals at a stage ("purchase order", "negotiation" …) and whether its approval is still waiting."""
    M = _models()
    crm = M["crm"]
    from models.crm import SOURCING_STAGE_STEPS, SALES_STAGE_STEPS
    want_wait = bool(re.search(r"\b(approval|approvals|approve|waiting|pending|stuck)\b", p["raw"].lower()))
    cards, parts = [], []
    for kind, stage in p["deal_stage"].items():
        if not _perm(user, CATS[kind]["mods"]):
            continue
        Deal = CATS[kind]["model"]
        Step = crm.CRMSourcingStep if kind == "sdeal" else crm.CRMSalesStep
        need = [k for k, _l, t in (SOURCING_STAGE_STEPS if kind == "sdeal" else SALES_STAGE_STEPS).get(stage, []) if t == "approval"]
        w = [Deal.stage == stage] + ([Deal.assigned_to == user.username] if p.get("mine") else []) + _scope_w(kind)
        deals = (await db.execute(select(Deal).where(*w).order_by(Deal.updated_at.desc().nullslast()).limit(200))).scalars().all()
        steps = {}
        if deals and need:
            for st in (await db.execute(select(Step).where(Step.deal_id.in_([x.id for x in deals]), Step.stage == stage,
                                                         Step.step_key.in_(need)))).scalars().all():
                steps.setdefault(st.deal_id, {})[st.step_key] = st
        rows = []
        for dl in deals:
            got = steps.get(dl.id, {})
            waiting = [k for k in need if not (k in got and got[k].status == "approved")]
            if want_wait and need and not waiting:
                continue
            it = item(kind, dl)
            if need:
                it["badge"] = ("Waiting: " + ", ".join(nice(k.split("_")[-1]) for k in waiting)) if waiting else "Approved"
                who = [got[k].assigned_to for k in waiting if k in got and got[k].assigned_to]
                if who:
                    it["sub"] = (it["sub"] + " · with " + ", ".join(dict.fromkeys(who))).strip(" ·")
            rows.append(it)
        lab = dict(__import__("models.crm", fromlist=["x"]).SOURCING_STAGES if kind == "sdeal" else
                   __import__("models.crm", fromlist=["x"]).SALES_STAGES).get(stage, nice(stage))
        title = f"{CATS[kind]['label']} at {lab}" + (" — approval waiting" if want_wait and need else "")
        cards.append({"title": title, "icon": CATS[kind]["icon"], "total": len(rows), "items": rows[:PAGE],
                      "more": {"cat": kind, "filters": {"dstage": stage}, "offset": PAGE} if len(rows) > PAGE and not want_wait else None})
        parts.append(f"{CATS[kind]['label']}: {len(rows):,}")
    if not cards:
        return {"text": DENY, "deny": True}
    if all(not c["items"] for c in cards):
        what = "waiting for approval at" if want_wait else "at"
        rel = []
        for kind in p["deal_stage"]:
            if _perm(user, CATS[kind]["mods"]):
                card, _e = await aggregate(db, user, {"terms": [], "date": None, "status": None, "stage": None, "_filters": {}},
                                           kind, "stage")
                if card and card["items"]:
                    card["title"] = f"{CATS[kind]['label']} by stage (all)"
                    rel.append(card)
        ap = await approvals(db, user, p)
        rel += ap.get("cards") or []
        return {"text": f"No deals are {what} {p['deal_stage_label'].title()} right now. Here's where deals are, and what's waiting:",
                "cards": rel}
    return {"text": ("Waiting for approval at " if want_wait else "Deals at ") + p["deal_stage_label"].title() + " — "
                    + ", ".join(parts) + ". Click a deal to see its approvals.", "cards": [c for c in cards if c["items"]]}


async def approvals(db, user, p):
    """Everything waiting for approval / verification the user can see."""
    M = _models()
    crm = M["crm"]
    out = []

    async def cnt(model, *w):
        return (await db.execute(select(func.count()).select_from(model).where(*w, *_scope_model(model)))).scalar() or 0
    rows = []
    if _perm(user, CATS["return"]["mods"]):
        rows.append(("Returns waiting for approval", "return", {"status": "pending"},
                     await cnt(M["Return"], M["Return"].approval_status == "pending")))
    if _perm(user, CATS["reopen"]["mods"]):
        rows.append(("Deal ReOpen Requests", "reopen", {"status": "pending"},
                     await cnt(crm.DealReopenRequest, crm.DealReopenRequest.status == "pending")))
    if _perm(user, CATS["po"]["mods"]):
        rows.append(("Purchase Orders not verified", "po", {"verified": "0"},
                     await cnt(crm.CRMPurchaseOrder, crm.CRMPurchaseOrder.verified.isnot(True))))
    if _perm(user, CATS["so"]["mods"]):
        rows.append(("Sales Orders not verified", "so", {"verified": "0"},
                     await cnt(crm.CRMSalesOrder, crm.CRMSalesOrder.verified.isnot(True))))
    if _perm(user, CATS["spay"]["mods"]):
        rows.append(("Supplier payments not verified", "spay", {"verified": "0"},
                     await cnt(crm.SupplierPayment, crm.SupplierPayment.verified.isnot(True))))
    if _perm(user, CATS["receipt"]["mods"]):
        rows.append(("Customer receipts not verified", "receipt", {"verified": "0"},
                     await cnt(crm.CustomerReceipt, crm.CustomerReceipt.verified.isnot(True))))
    if _perm(user, CATS["contact"]["mods"]):
        rows.append(("Accounts with KYC not verified", "contact", {"kyc": "0"},
                     await cnt(crm.CRMContact, crm.CRMContact.kyc_verified.isnot(True), crm.CRMContact.is_trashed.isnot(True))))
    if _perm(user, CATS["dquote"]["mods"]):
        DQ = M["DealerQuotation"]
        rows.append(("Dealer payments to verify", "dquote", {"status": "pending"},
                     await cnt(DQ, DQ.payment_status.isnot(None), DQ.payment_verified_at.is_(None))))
    if _perm(user, CATS["partsrc"]["mods"]):
        PSR = M["PartSourcingRequest"]
        rows.append(("Part sourcing to review", "partsrc", {"status": "pending"},
                     await cnt(PSR, or_(PSR.review_status == "pending", PSR.status == "pending"))))
    steps = []
    if _perm(user, CATS["sdeal"]["mods"]) or _perm(user, CATS["cdeal"]["mods"]):
        for Step, Deal, k, num in ((crm.CRMSourcingStep, crm.CRMSourcingDeal, "sdeal", "deal_number"),
                                   (crm.CRMSalesStep, crm.CRMSalesOpportunity, "cdeal", "opp_number")):
            if not _perm(user, CATS[k]["mods"]):
                continue
            rs = (await db.execute(select(Step, Deal).join(Deal, Step.deal_id == Deal.id)
                                   .where(Step.status == "pending", *_scope_w(k)).order_by(Step.created_at.desc()).limit(PAGE))).all()
            for s, dl in rs:
                steps.append({"label": getattr(dl, num), "sub": f"{nice(s.step_key)} · {nice(s.stage)} · "
                                                              f"{s.assigned_to or 'unassigned'}", "badge": "Pending",
                              "ref": f"{k}:{dl.id}", "url": CATS[k]["url"](dl)})
    items = [{"label": t, "sub": "", "badge": f"{n:,}", "ask": {"cat": k, "filters": f, "offset": 0}}
             for t, k, f, n in rows if n]
    cards = []
    if items:
        cards.append({"title": "Waiting for approval / verification", "icon": "bi-hourglass-split", "items": items})
    if steps:
        cards.append({"title": "Deal approval steps pending", "icon": "bi-check2-square", "items": steps})
    if not cards:
        return {"text": "Nothing is waiting for approval right now. 🎉"}
    return {"text": "Here's what's waiting. Click a line to see the items.", "cards": cards}


# ───────────────────────── files & documents ─────────────────────────
DOC_FIELDS = {
    # cat: [(field, label, kind)]
    "contact": [("gstin_doc_path", "GST Certificate", "kyc"), ("pan_doc_path", "PAN", "kyc"),
                ("bank_cheque_doc_path", "Cancelled Cheque", "kyc"), ("msme_doc_path", "MSME", "kyc"),
                ("director1_doc_path", "Director 1 ID", "kyc"), ("director2_doc_path", "Director 2 ID", "kyc"),
                ("vendor_form_doc_path", "Vendor Form", "kyc")],
    "sdeal": [("product_records_file", "Product Records", "file"), ("purchase_invoice_path", "Purchase Invoice", "invoice"),
              ("purchase_order_path", "Purchase Order", "po"), ("eway_bill_path", "E-Way Bill", "eway"),
              ("quote_received_path", "Quote Received", "file")],
    "cdeal": [("product_records_file", "Product Records", "file")],
    "quote": [("invoice_path", "Invoice", "invoice"), ("payment_snapshot_path", "Payment Proof", "payment")],
    "po": [("invoice_path", "Invoice", "invoice"), ("payment_snapshot_path", "Payment Proof", "payment")],
    "spay": [("invoice_path", "Invoice", "invoice"), ("payment_photo_path", "Payment Photo", "payment")],
    "receipt": [("invoice_path", "Invoice", "invoice"), ("payment_photo_path", "Payment Photo", "payment")],
    "sale": [("invoice_file_path", "Uploaded Invoice", "invoice")],
    "partsale": [("invoice_file_path", "Invoice", "invoice")],
    "grn": [("file_path", "GRN Invoice", "invoice"), ("po_file", "Purchase Order", "po"),
            ("eway_bill_file", "E-Way Bill", "eway"), ("vehicle_image_file", "Vehicle Photo", "photo")],
    "partsgrn": [("po_file", "Purchase Order", "po"), ("invoice_file", "Invoice", "invoice"),
                 ("eway_bill_file", "E-Way Bill", "eway"), ("vehicle_seal_file", "Vehicle Seal", "photo"),
                 ("vehicle_image_file", "Vehicle Photo", "photo")],
    "ticket": [("photo1_path", "Attachment 1", "photo"), ("photo2_path", "Attachment 2", "photo")],
}
DOC_DIRS = {"contact": ["crm", "accounts"], "sdeal": ["crm"], "cdeal": ["crm"], "quote": ["crm", "quotes"],
            "po": ["crm"], "spay": ["crm", "accounts"], "receipt": ["crm", "accounts"], "sale": ["", "invoices"],
            "partsale": ["", "invoices"], "grn": ["grn"], "partsgrn": ["parts_grn"], "ticket": ["tickets"]}


def resolve_file(key, value):
    """Stored value (bare name, uploads/…, /app/uploads/…) → real path under uploads/, or None."""
    import os
    if not value:
        return None
    base = os.path.realpath(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "uploads"))
    v = str(value).replace("\\", "/")
    cands = []
    if "uploads/" in v:
        cands.append(os.path.join(base, v.split("uploads/", 1)[1]))
    for sub in DOC_DIRS.get(key, []) + [""]:
        cands.append(os.path.join(base, sub, v.lstrip("/")))
        cands.append(os.path.join(base, sub, os.path.basename(v)))
    for cnd in cands:
        rp = os.path.realpath(cnd)
        if rp.startswith(base + os.sep) and os.path.isfile(rp):
            return rp
    return None


def file_links(key, o, kinds=None):
    out = []
    for field, label, kind in DOC_FIELDS.get(key, []):
        if kinds and kind not in kinds:
            continue
        v = getattr(o, field, None)
        if v and resolve_file(key, v):   # only files that are really on the server
            out.append({"name": label, "url": f"/assistant/download?ref={key}:{o.id}&f={field}", "kind": kind})
    return out


KIND_WORDS = {"kyc": "kyc", "gst": "kyc", "pan": "kyc", "cheque": "kyc", "msme": "kyc", "aadhaar": "kyc",
              "invoice": "invoice", "invoices": "invoice", "bill": "invoice", "eway": "eway", "e-way": "eway",
              "ewaybill": "eway", "po": "po", "payment": "payment", "proof": "payment", "photo": "photo",
              "photos": "photo", "challan": "dc", "dc": "dc"}


async def documents(db, user, p):
    """KYC / invoices / e-way bills / POs / payment proofs / photos / DC — find by name or number."""
    low = p["raw"].lower()
    kinds = {KIND_WORDS[w] for w in re.findall(r"[a-z\-]+", low) if w in KIND_WORDS}
    terms = [t for t in p["terms"] if t not in KIND_WORDS and t not in (
        "bill", "copy", "copies", "print", "download", "give", "send", "share", "get", "need", "pdf", "file", "files",
        "delivery", "tax", "certificate", "card", "proof", "attachment", "attach")]
    M = _models()
    cards = []
    links = []
    # sales invoices (Tax Invoice + Delivery Challan), one row per invoice number
    sale_side = (kinds & {"invoice", "dc"}) or (not kinds and "sale" in (p.get("cats") or []))
    if sale_side and _perm(user, CATS["sale"]["mods"]) and not (set(p.get("cats") or []) - {"sale", "rental"}):
        Sale = M["Sale"]
        inv_key = func.coalesce(func.nullif(func.trim(Sale.invoice_no), ""), Sale.sale_number)
        w = _scope_w("sale")
        for t in terms:
            w.append(or_(func.lower(Sale.invoice_no).like(f"%{t}%"), func.lower(func.coalesce(Sale.customer_name, "")).like(f"%{t}%")))
        if p.get("date"):
            a, b = p["date"]
            w += [Sale.sold_at >= datetime.combine(a, datetime.min.time()),
                  Sale.sold_at < datetime.combine(b + timedelta(days=1), datetime.min.time())]
        if p.get("_filters", {}).get("user"):
            w.append(Sale.sold_by == p["_filters"]["user"])
        n_inv = (await db.execute(select(func.count(func.distinct(inv_key))).where(*w))).scalar() or 0
        rows = (await db.execute(select(inv_key, func.count(), func.sum(Sale.sale_price), func.max(Sale.sold_at),
                                        func.max(Sale.customer_name), func.min(func.cast(Sale.id, String)),
                                        func.max(Sale.invoice_file_path))
                                 .where(*w).group_by(inv_key).order_by(func.max(Sale.sold_at).desc()).limit(10))).all()
        if rows:
            items = []
            for inv, n, amt, at, cust, sid, upl in rows:
                fl = [{"name": "Tax Invoice", "url": f"/invoices/print/{sid}", "kind": "print"},
                      {"name": "Delivery Challan", "url": f"/invoices/waybill/{sid}", "kind": "print"}]
                if upl and resolve_file("sale", upl):
                    fl.append({"name": "Uploaded invoice", "url": f"/assistant/download?ref=sale:{sid}&f=invoice_file_path",
                               "kind": "file"})
                items.append({"label": inv, "sub": " · ".join(x for x in (cust, f"{n} tag{'s' if n != 1 else ''}", money(amt), d(at)) if x),
                              "badge": "", "ref": f"sale:{sid}", "url": f"/invoices/print/{sid}", "files": fl})
            cards.append({"title": "Invoices", "icon": "bi-file-earmark-pdf", "total": n_inv, "items": items,
                          "note": "Tax Invoice / Delivery Challan open ready to print — use Print → Save as PDF."})
            links = _download_links(user, ["sale"], dict(p, terms=terms))
            if links:
                links[0]["name"] = "Download invoice list (CSV)"
            if not (kinds - {"invoice", "dc"}):
                more = f" Showing the latest 10 of {n_inv:,}." if n_inv > 10 else ""
                return {"text": f"{n_inv:,} invoice{'s' if n_inv != 1 else ''}" + (f" — {_bits(dict(p, terms=terms))}" if _bits(dict(p, terms=terms)) else "")
                                + f". Click Tax Invoice / Delivery Challan to open and print or save as PDF.{more}",
                        "cards": cards, "links": links}
    order = ["contact", "sdeal", "grn", "partsgrn", "po", "quote", "spay", "receipt", "sale", "partsale", "ticket", "cdeal"]
    if kinds == {"kyc"}:
        order = ["contact"]
    asked = [k for k in p.get("cats") or [] if k in DOC_FIELDS]
    if asked:   # "GRN documents", "PO invoice" → only those lists
        order = asked
    for k in order:
        if k not in DOC_FIELDS or not _perm(user, CATS[k]["mods"]):
            continue
        fields = [f for f, _l, kd in DOC_FIELDS[k] if not kinds or kd in kinds]
        if not fields:
            continue
        c = CATS[k]
        model = c["model"]
        has = or_(*[and_(getattr(model, f).isnot(None), getattr(model, f) != "") for f in fields])
        w = (c["base"]() if c.get("base") else []) + [has] + _scope_w(k)
        idc = None
        if terms:
            S = String
            cols = list(c.get("text") or []) + list(c.get("ids") or [])
            if k == "sale":
                cols.append(model.invoice_no)
            idc = and_(*[or_(*[func.lower(func.cast(col, S)).like(f"%{t}%") for col in cols]) for t in terms])
            w.append(idc)
        if p.get("date") and c.get("date") is not None:
            a, b = p["date"]
            w += [c["date"] >= datetime.combine(a, datetime.min.time()),
                  c["date"] < datetime.combine(b + timedelta(days=1), datetime.min.time())]
        order_col = c.get("date") if c.get("date") is not None else model.id
        rows = (await db.execute(select(model).where(*w).order_by(order_col.desc().nullslast()).limit(40))).scalars().all()
        items = []
        for o in rows:
            it = item(k, o)
            it["files"] = file_links(k, o, kinds or None)
            if it["files"]:
                items.append(it)
            if len(items) >= PAGE:
                break
        if items:
            cards.append({"title": f"{c['label']} — documents", "icon": "bi-paperclip", "items": items})
        if len(cards) >= 4:
            break
    if "dc" in kinds and _perm(user, CATS["rental"]["mods"]):
        RN = M["RentalRecord"]
        w = [RN.rental_type == "returnable"]
        if terms:
            w.append(or_(*[func.lower(func.coalesce(RN.rental_number, "")).like(f"%{t}%") for t in terms]
                         + [func.lower(func.coalesce(RN.delivery_challan, "")).like(f"%{t}%") for t in terms]
                         + [func.lower(func.coalesce(RN.customer_company, "")).like(f"%{t}%") for t in terms]))
        rows = (await db.execute(select(RN).where(*w).order_by(RN.created_at.desc()).limit(PAGE))).scalars().all()
        if rows:
            cards.append({"title": "Returnable Challans", "icon": "bi-truck", "items": [
                dict(item("rental", r), files=[{"name": "Returnable Challan", "url": f"/rentals/{r.id}/challan",
                                                "kind": "print"}]) for r in rows]})
    if not cards:
        return {"text": "No documents found" + (f" for “{' '.join(terms)}”" if terms else "") +
                        ". Try a name or number, e.g. “KYC of Sharma Traders”, “invoice INV-102”, “e-way bill LOT-42”."}
    return {"text": "Documents found — click a file to download it, or an item to see more.", "cards": cards, "links": links}


# ───────────────────────── detail (go deeper) ─────────────────────────
async def open_ref(db, user, refstr):
    build()
    try:
        key, rid = refstr.split(":", 1)
    except ValueError:
        return {"text": "Not found."}
    c = CATS.get(key)
    if not c or not _perm(user, c["mods"]) or c.get("no_open"):
        return {"text": DENY, "deny": True}
    model = c["model"]
    pk = _pk(model, rid)
    o = await db.get(model, pk) if pk is not None else None
    if o is None:
        return {"text": "That record was not found (it may have been deleted)."}
    scw = _scope_w(c.get("open_as", key) if key not in SCOPED else key)
    if scw and not (await db.execute(select(model.id).where(model.id == o.id, *scw))).first():
        return {"text": DENY, "deny": True}
    fn = DETAILS.get(key)
    det = {"facts": [], "groups": [], "files": file_links(key, o)}
    if fn:
        await fn(db, user, o, det)
    hist = await recent_changes(db, model.__tablename__, o.id)
    if hist:
        det["groups"].insert(0, {"title": "Recent changes", "icon": "bi-clock-history", "items": hist})
    head = item(key, o)
    return {"text": "", "detail": {"title": head["label"], "sub": head["sub"], "badge": head["badge"],
                                   "icon": c["icon"], "kind": c["label"], "url": head["url"],
                                   "facts": [[a, str(b)] for a, b in det["facts"] if b not in (None, "")],
                                   "files": det["files"], "groups": [g for g in det["groups"] if g.get("items")]}}


async def recent_changes(db, table, rid, n=4):
    """Last few audit entries for one record: what was done, by whom, when, and which fields
    changed (names only — values can be personal). Looks back one year; audit_logs has no
    record_id index, so the lookup is time-boxed and skipped if slow."""
    from models.engines import AuditLog
    from sqlalchemy import text as sqltext
    since = app_now() - timedelta(days=365)
    try:
        async with db.begin_nested():
            await db.execute(sqltext("SET LOCAL statement_timeout = 2500"))
            rows = (await db.execute(select(AuditLog).where(AuditLog.table_name == table, AuditLog.record_id == str(rid),
                                                            AuditLog.timestamp >= since)
                                     .order_by(AuditLog.timestamp.desc()).limit(n))).scalars().all()
    except Exception:
        return []
    out = []
    for a in rows:
        fields = []
        for raw in (a.new_value, a.old_value):
            try:
                import json as _j
                v = _j.loads(raw) if raw else None
                if isinstance(v, dict):
                    fields += [k for k in v.keys() if k not in fields]
            except (ValueError, TypeError):
                pass
        hidden = {"password", "password_hash", "mfa_secret", "token", "portal_password_hash"}
        fields = [f.replace("_", " ") for f in fields if f not in hidden][:4]
        out.append({"label": nice(a.action or "change").replace("Crm ", "").strip(),
                    "sub": " · ".join(x for x in (f"by {a.username}" if a.username else "", d(a.timestamp, True),
                                                  ("changed: " + ", ".join(fields)) if fields else "") if x),
                    "badge": "", "ref": None, "url": None})
    return out


async def _rel(db, user, key, filters, title=None, p=None):
    if not _perm(user, CATS[key]["mods"]):
        return None
    total, items = await list_cat(db, user, key, p or {"terms": [], "date": None, "status": None, "stage": None}, filters)
    more = {"cat": key, "filters": filters, "offset": PAGE} if total > PAGE else None
    return {"title": f"{title or CATS[key]['label']} ({total:,})", "icon": CATS[key]["icon"], "items": items, "more": more}


async def _contact_name(db, cid):
    if not cid:
        return None
    from models.crm import CRMContact
    c = await db.get(CRMContact, cid)
    return c


def _contact_item(c):
    return item("contact", c) if c is not None else None


async def det_tag(db, user, o, det):
    M = _models()
    lot = await db.get(M["Lot"], o.lot_id) if o.lot_id else None
    det["facts"] += [("Make / Model", " ".join(x for x in (o.brand, o.model) if x)), ("Serial", o.serial_no),
                     ("Category", o.sub_category or o.device_type), ("CPU", " ".join(x for x in (o.cpu, o.generation) if x)),
                     ("RAM", o.total_ram_size or o.ram_summary or (f"{o.ram_gb} GB" if o.ram_gb else "")),
                     ("Storage", o.total_hdd_size or o.hdd_summary or (f"{o.storage_gb} GB" if o.storage_gb else "")),
                     ("Grade", ev(o.grade)), ("Stage", stage_label(o.current_stage)), ("Entity", o.entity),
                     ("Lot", lot.lot_number if lot else ""), ("GRN", o.grn_number), ("Invoice No.", o.invoice_number),
                     ("Location", " / ".join(x for x in (o.warehouse, o.floor, o.bin_location) if x)),
                     ("Replaced by", o.replace_with_barcode or o.replaced), ("Added", d(o.created_at))]
    if lot and _perm(user, CATS["lot"]["mods"]):
        det["groups"].append({"title": "Lot", "icon": "bi-box-seam", "items": [item("lot", lot)]})
    for g in (await _rel(db, user, "stagemove", {"device": o.id}, "Stage history"),
              await _rel(db, user, "sale", {"device": o.id}),
              await _rel(db, user, "return", {"device": o.id}),
              await _rel(db, user, "partreq", {"device": o.id}),
              await _rel(db, user, "ticket", {"device": o.id}),
              # Interlinks (2026-12-11): the repair work done on it and any Block / Hold
              await _rel(db, user, "workorder", {"device": o.id}, "Work IDs (repair / QC)"),
              await _rel(db, user, "block", {"device": o.id}, "Block / Hold")):
        if g and not (g["title"].endswith("(0)") and g["title"].startswith(("Work IDs", "Block"))):
            det["groups"].append(g)
    if _perm(user, CATS["sale"]["mods"]):
        s = (await db.execute(select(M["Sale"]).where(M["Sale"].device_id == o.id).order_by(M["Sale"].sold_at.desc())
                              .limit(1))).scalars().first()
        if s:
            det["files"] += [{"name": "Tax Invoice", "url": f"/invoices/print/{s.id}", "kind": "print"},
                             {"name": "Delivery Challan", "url": f"/invoices/waybill/{s.id}", "kind": "print"}] \
                + file_links("sale", s)


async def det_lot(db, user, o, det):
    M = _models()
    Device = M["Device"]
    det["facts"] += [("Supplier", o.supplier_name or o.vendor_name), ("Quantity", o.qty), ("Invoice No.", o.invoice_no),
                     ("Invoice Date", d(o.invoice_date)), ("Purchase Date", d(o.purchase_date)),
                     ("GRN No.", o.grn_number_new or o.grn_system_number), ("PO No.", o.po_number),
                     ("E-Way Bill", o.e_way_bill), ("Vehicle", o.vehicle_number), ("Condition", o.condition),
                     ("Created by", o.created_by), ("Created", d(o.created_at))]
    from models.role_permissions import has_perm
    if role_of(user) == "admin" or has_perm(role_of(user), "lots", "pricing"):
        det["facts"] += [("Invoice Value", money(o.invoice_value)), ("Buying Price", money(o.buying_price))]
    if _perm(user, CATS["tag"]["mods"]):
        rows = (await db.execute(select(Device.current_stage, func.count()).where(
            Device.lot_id == o.id, Device.is_trashed.isnot(True), Device.deleted_at.is_(None))
            .group_by(Device.current_stage))).all()
        det["groups"].append({"title": "Tags by stage", "icon": "bi-bar-chart", "items": [
            {"label": stage_label(st) or "—", "sub": "", "badge": f"{n:,}",
             "ask": {"cat": "tag", "filters": {"lot": str(o.id), "stage": ev(st)}, "offset": 0}}
            for st, n in sorted(rows, key=lambda r: -r[1])]})
        g = await _rel(db, user, "tag", {"lot": o.id}, "Tags in this lot")
        if g:
            det["groups"].append(g)
    if _perm(user, CATS["grn"]["mods"]):
        from models.grn_import import GRNLot
        G = M["GRNImport"]
        grns = (await db.execute(select(G).where(or_(G.lot_id == o.id, G.id.in_(
            select(GRNLot.grn_id).where(GRNLot.lot_id == o.id))), G.is_deleted.isnot(True)))).scalars().all()
        if grns:
            det["groups"].append({"title": "GRN", "icon": "bi-receipt", "items": [item("grn", g) for g in grns[:PAGE]]})
            for g in grns[:3]:
                det["files"] += file_links("grn", g)
    g = await _rel(db, user, "sdeal", {"lot": o.id}, "Supplier deal")
    if g:
        det["groups"].append(g)


async def det_grn(db, user, o, det):
    det["facts"] += [("GRN No.", o.grn_number), ("Lot", o.lot_number), ("Sender", o.sender_name), ("Entity", o.entity),
                     ("Invoice No.", o.invoice_number), ("Invoice Date", d(o.invoice_date)), ("Quantity", o.quantity),
                     ("Physical Qty", o.physical_quantity), ("PO No.", o.po_number), ("E-Way Bill", o.e_way_bill),
                     ("Vehicle", o.vehicle_number), ("GRN Date", d(o.grn_date)), ("Validated", "Yes" if o.validated else "No"),
                     ("Created by", o.created_by)]
    if _perm(user, CATS["lot"]["mods"]) and o.lot_id:
        lot = await db.get(_models()["Lot"], o.lot_id)
        if lot:
            det["groups"].append({"title": "Lot", "icon": "bi-box-seam", "items": [item("lot", lot)]})
    det["files"].insert(0, {"name": "GRN Document", "url": f"/grn/download/{o.id}", "kind": "print"}) if o.file_path else None


async def det_sale(db, user, o, det):
    M = _models()
    dev = await db.get(M["Device"], o.device_id) if o.device_id else None
    det["facts"] += [("Sale No.", o.sale_number), ("Invoice No.", o.invoice_no), ("Customer", o.customer_name),
                     ("Phone", o.customer_phone), ("State", o.customer_state), ("Sale Price", money(o.sale_price)),
                     ("Payment", nice(o.payment_mode)), ("Sales Person", o.sales_person or o.sold_by),
                     ("Sold On", d(o.sold_at, True)), ("Channel", nice(o.sale_channel)),
                     ("Transport", " · ".join(x for x in (nice(o.transport_mode), o.transport_via, o.tracking_number) if x)),
                     ("Delivery", nice(o.delivery_status)), ("Warranty", " ".join(x for x in (
                         nice(o.warranty_type), d(o.warranty_expires_at) and "till " + d(o.warranty_expires_at)) if x)),
                     ("Billing Entity", o.company_name)]
    if dev and _perm(user, CATS["tag"]["mods"]):
        det["groups"].append({"title": "Tag", "icon": "bi-upc-scan", "items": [item("tag", dev)]})
    g = await _rel(db, user, "return", {"sale": o.id})
    if g:
        det["groups"].append(g)
    det["files"] = [{"name": "Tax Invoice", "url": f"/invoices/print/{o.id}", "kind": "print"},
                    {"name": "Delivery Challan", "url": f"/invoices/waybill/{o.id}", "kind": "print"}] + det["files"]


async def det_return(db, user, o, det):
    M = _models()
    det["facts"] += [("CN No.", o.cn_number), ("Customer", o.customer_name), ("Phone", o.customer_phone),
                     ("Return Date", d(o.return_date)), ("Type", nice(o.return_type)), ("Reason", o.reason),
                     ("Complaint", o.complaint_text), ("Condition", o.condition_on_return), ("Action", o.action_taken),
                     ("Approval", nice(o.approval_status)), ("Approved by", o.approved_by),
                     ("Rejection Reason", o.rejection_reason), ("CN Stage", o.cn_stage), ("Refund", money(o.refund_amount)),
                     ("Warranty", nice(o.warranty_status)), ("Repair Cost", money(o.repair_cost)),
                     ("Debit Note", " ".join(x for x in (o.debit_note_number, money(o.debit_note_amount)) if x)),
                     ("Processed by", o.processed_by)]
    dev = await db.get(M["Device"], o.device_id) if o.device_id else None
    if dev and _perm(user, CATS["tag"]["mods"]):
        det["groups"].append({"title": "Tag", "icon": "bi-upc-scan", "items": [item("tag", dev)]})
    s = await db.get(M["Sale"], o.sale_id) if o.sale_id else None
    if s and _perm(user, CATS["sale"]["mods"]):
        det["groups"].append({"title": "Original sale", "icon": "bi-cart-check", "items": [item("sale", s)]})
    det["files"].append({"name": "Return Receipt", "url": f"/returns/{o.id}/receipt", "kind": "print"})


async def det_contact(db, user, o, det):
    det["facts"] += [("Code", o.contact_code), ("Type", nice(o.contact_type)), ("Person", o.contact_person),
                     ("Phone", o.phone), ("Email", o.email), ("GSTIN", o.gstin), ("PAN", o.pan),
                     ("City", ", ".join(x for x in (o.city, o.state) if x)), ("Entity", o.from_entity),
                     ("Account Manager", o.assigned_to), ("Credit Limit", money(o.credit_limit)),
                     ("Credit Days", o.credit_days), ("Outstanding", money(o.outstanding)),
                     ("KYC", ("Verified by " + (o.kyc_verified_by or "") + " " + d(o.kyc_verified_at)).strip()
                      if o.kyc_verified else "Not verified"),
                     ("Credit", "Verified" if o.credit_verified else "Not verified"), ("Status", nice(o.status))]
    for k in ("sdeal", "cdeal", "quote", "po", "so", "spay", "receipt"):
        g = await _rel(db, user, k, {"contact": o.id})
        if g:
            det["groups"].append(g)


async def det_dealer(db, user, o, det):
    det["facts"] += [("Code", o.dealer_code), ("Person", o.contact_person or " ".join(x for x in (o.first_name, o.last_name) if x)),
                     ("Phone", o.phone), ("Email", o.email), ("GSTIN", o.gstin),
                     ("City", ", ".join(x for x in (o.city, o.state) if x)), ("Type", o.dealer_type),
                     ("Category", o.dealer_sub_category), ("Assigned to", o.assigned_to),
                     ("Credit Limit", money(o.credit_limit)), ("Outstanding", money(o.outstanding_amount)),
                     ("Total Purchases", money(o.total_purchases)), ("Last Sale", d(o.last_sale_date)),
                     ("Status", o.status), ("Added", d(o.created_at))]
    # Interlinks (2026-12-11): the latest call, the follow-up due and open leads
    try:
        from models.dealers import DealerCall, DealerOrder
        from models.dealer_lead import DealerLead
        call = (await db.execute(select(DealerCall).where(DealerCall.dealer_id == o.id)
                                 .order_by(DealerCall.call_date.desc()).limit(1))).scalars().first()
        if call:
            det["facts"] += [("Last Call", f"{d(call.call_date)} · {nice(call.call_outcome or '')} · {call.called_by}".strip(" ·")),
                             ("Next Follow-up", d(call.next_followup_date) if call.next_followup_date else "")]
        leads = (await db.execute(select(func.count()).select_from(DealerLead).where(DealerLead.dealer_id == o.id))).scalar() or 0
        if leads:
            det["facts"].append(("Leads", f"{leads:,}"))
        due = (await db.execute(select(func.count(), func.coalesce(func.sum(DealerOrder.due_amount), 0)).where(
            DealerOrder.dealer_id == o.id, DealerOrder.due_amount > 0, DealerOrder.payment_due_date.isnot(None),
            DealerOrder.payment_due_date < app_now()))).first()
        if due and due[0]:
            det["facts"].append(("Payments Overdue", f"{due[0]:,} order(s) · {money(due[1])}"))
    except Exception:
        await db.rollback()
    for k in ("dquote", "dealercn", "receipt"):
        g = await _rel(db, user, k, {"dealer": o.id})
        if g:
            det["groups"].append(g)
    if o.crm_contact_id and _perm(user, CATS["contact"]["mods"]):
        c = await _contact_name(db, o.crm_contact_id)
        if c:
            det["groups"].append({"title": "Account", "icon": "bi-building", "items": [item("contact", c)]})


async def _deal_common(db, user, o, det, kind):
    from services import deal_close  # noqa: F401  (labels only)
    c = await _contact_name(db, o.contact_id)
    if c is not None and _perm(user, CATS["contact"]["mods"]):
        det["groups"].append({"title": "Account", "icon": "bi-building", "items": [item("contact", c)]})
    M = _models()
    crm = M["crm"]
    Step = crm.CRMSourcingStep if kind == "sdeal" else crm.CRMSalesStep
    steps = (await db.execute(select(Step).where(Step.deal_id == o.id).order_by(Step.created_at.desc()).limit(8))).scalars().all()
    if steps:
        det["groups"].append({"title": "Approvals", "icon": "bi-check2-square", "items": [
            {"label": nice(s.step_key), "sub": " · ".join(x for x in (nice(s.stage), s.assigned_to,
                                                                    s.acted_by and f"by {s.acted_by} {d(s.acted_at)}") if x),
             "badge": nice(s.status), "ref": None, "url": None,
             "files": [{"name": "Attachment", "url": f"/assistant/download?ref={kind}step:{s.id}&f=file_path",
                        "kind": "file"}] if s.file_path else []} for s in steps]})


async def det_sdeal(db, user, o, det):
    det["facts"] += [("Deal No.", o.deal_number), ("Title", o.title), ("Stage", nice(o.stage)), ("Outcome", nice(o.outcome)),
                     ("Device Type", o.device_type), ("Est. Qty", o.est_quantity), ("Material", o.material_type),
                     ("Our Offer", money(o.our_offer_total)), ("Final Price", money(o.final_price_total)),
                     ("Expected Close", d(o.expected_close_date)), ("Account Manager", o.assigned_to),
                     ("Priority", nice(o.priority)), ("Won", d(o.won_at)), ("Lost", d(o.lost_at)), ("Closed", d(o.closed_at)),
                     ("Reason", o.win_loss_reason), ("Created", d(o.created_at))]
    await _deal_common(db, user, o, det, "sdeal")
    for k in ("quote", "po"):
        g = await _rel(db, user, k, {"sdeal": o.id})
        if g:
            det["groups"].append(g)
    if o.linked_lot_id and _perm(user, CATS["lot"]["mods"]):
        lot = await db.get(_models()["Lot"], o.linked_lot_id)
        if lot:
            det["groups"].append({"title": "Lot", "icon": "bi-box-seam", "items": [item("lot", lot)]})


async def det_cdeal(db, user, o, det):
    det["facts"] += [("Deal No.", o.opp_number), ("Title", o.title), ("Stage", nice(o.stage)), ("Outcome", nice(o.outcome)),
                     ("Buyer Type", nice(o.buyer_type)), ("Device Type", o.device_type), ("Required Qty", o.required_qty),
                     ("Grade", o.grade_required), ("Budget / unit", money(o.budget_per_unit)),
                     ("Estimated Value", money(o.estimated_value)), ("Expected Close", d(o.expected_close_date)),
                     ("Account Manager", o.assigned_to), ("Won", d(o.won_at)), ("Lost", d(o.lost_at)),
                     ("Closed", d(o.closed_at)), ("Reason", o.win_loss_reason), ("Created", d(o.created_at))]
    await _deal_common(db, user, o, det, "cdeal")
    for k in ("quote", "so"):
        g = await _rel(db, user, k, {"cdeal": o.id})
        if g:
            det["groups"].append(g)


async def _lines(db, Item, fk, val, fmt):
    rows = (await db.execute(select(Item).where(getattr(Item, fk) == val).limit(12))).scalars().all()
    return [fmt(r) for r in rows]


async def det_quote(db, user, o, det):
    crm = _models()["crm"]
    det["facts"] += [("Quote No.", o.quote_number), ("Date", d(o.quote_date)), ("Valid / Close by", d(o.valid_until)),
                     ("Total", money(o.total_amount)), ("Status", nice(o.status)), ("Payment", nice(o.payment_status)),
                     ("UTR", o.utr_number), ("Payment Terms", o.payment_terms), ("Created by", o.created_by)]
    items = await _lines(db, crm.CRMQuoteItem, "quote_id", o.id, lambda r: {
        "label": " ".join(x for x in (r.make, r.device_category or r.device_type) if x) or "Item",
        "sub": " · ".join(x for x in (r.cpu, r.ram, r.storage, r.grade, f"qty {r.quantity or 0}") if x),
        "badge": money(r.total_price), "ref": None, "url": None})
    det["groups"].append({"title": "Items", "icon": "bi-list-ul", "items": items})
    c = await _contact_name(db, o.contact_id)
    if c is not None and _perm(user, CATS["contact"]["mods"]):
        det["groups"].append({"title": "Account", "icon": "bi-building", "items": [item("contact", c)]})
    det["files"].insert(0, {"name": "Quote (print)", "url": f"/crm/quotes/{o.id}/print", "kind": "print"})


async def det_dquote(db, user, o, det):
    from models.dealer_quotation import DealerQuotationItem
    det["facts"] += [("Quote No.", o.quote_number), ("Customer", o.customer_name), ("Phone", o.dealer_phone),
                     ("GSTIN", o.dealer_gstin), ("Date", d(o.quote_date)), ("Expected Close", d(o.expected_close_date)),
                     ("Qty", o.total_quantity), ("Total", money(o.total_price)), ("Status", nice(o.status)),
                     ("Payment", ("Done — verified by " + (o.payment_verified_by or "")) if o.payment_verified_at
                      else ("Due" if o.payment_status else "")), ("Payment Ref", o.payment_ref),
                     ("Created by", o.created_by), ("Confirmed by", o.confirmed_by)]
    items = await _lines(db, DealerQuotationItem, "quotation_id", o.id, lambda r: {
        "label": r.model_name or r.product_name or "Item",
        "sub": " · ".join(x for x in (r.make, r.cpu, r.ram, r.storage, r.grade, f"qty {r.quantity or 0}") if x),
        "badge": money(r.total_price), "ref": None, "url": None})
    det["groups"].append({"title": "Items", "icon": "bi-list-ul", "items": items})
    if o.dealer_id and _perm(user, CATS["dealer"]["mods"]):
        dl = await db.get(_models()["Dealer"], o.dealer_id)
        if dl:
            det["groups"].append({"title": "Dealer", "icon": "bi-shop", "items": [item("dealer", dl)]})
    det["files"].insert(0, {"name": "Quotation (print)", "url": f"/dealer-quotations/{o.id}/print", "kind": "print"})


async def det_po(db, user, o, det):
    crm = _models()["crm"]
    det["facts"] += [("PO No.", o.po_number), ("PO Date", d(o.po_date)), ("Expected Delivery", d(o.expected_delivery_date)),
                     ("Total", money(o.total_amount)), ("Advance", money(o.advance_amount)), ("Status", nice(o.status)),
                     ("Payment", nice(o.payment_status)), ("UTR", o.utr_number),
                     ("Verified", ("Yes — " + (o.verified_by or "") + " " + d(o.verified_at)) if o.verified else "No"),
                     ("Supplier GSTIN", o.supplier_gstin), ("Issued by", o.issued_by), ("Created by", o.created_by)]
    items = await _lines(db, crm.CRMPOLineItem, "po_id", o.id, lambda r: {
        "label": r.item_name or r.description or "Item", "sub": " · ".join(
            x for x in (r.lot_number, r.grade, f"qty {r.quantity or 0}") if x), "badge": money(r.total_price),
        "ref": None, "url": None})
    det["groups"].append({"title": "Items", "icon": "bi-list-ul", "items": items})
    c = await _contact_name(db, o.contact_id)
    if c is not None and _perm(user, CATS["contact"]["mods"]):
        det["groups"].append({"title": "Supplier", "icon": "bi-building", "items": [item("contact", c)]})
    g = await _rel(db, user, "spay", {"po": o.id}, "Payments")
    if g:
        det["groups"].append(g)
    det["files"].insert(0, {"name": "PO (print)", "url": f"/crm/purchase-orders/{o.id}/print", "kind": "print"})


async def det_so(db, user, o, det):
    crm = _models()["crm"]
    det["facts"] += [("SO No.", o.so_number), ("SO Date", d(o.so_date)), ("Expected Delivery", d(o.expected_delivery_date)),
                     ("Total", money(o.total_amount)), ("Status", nice(o.status)),
                     ("Verified", ("Yes — " + (o.verified_by or "") + " " + d(o.verified_at)) if o.verified else "No"),
                     ("Payment Terms", o.payment_terms), ("Created by", o.created_by)]
    items = await _lines(db, crm.CRMSalesOrderItem, "so_id", o.id, lambda r: {
        "label": r.device_type or r.po_category or "Item", "sub": " · ".join(
            x for x in (r.material_type, r.grade, f"qty {r.quantity or 0}") if x), "badge": money(r.total_price),
        "ref": None, "url": None})
    det["groups"].append({"title": "Items", "icon": "bi-list-ul", "items": items})
    c = await _contact_name(db, o.contact_id)
    if c is not None and _perm(user, CATS["contact"]["mods"]):
        det["groups"].append({"title": "Customer", "icon": "bi-building", "items": [item("contact", c)]})
    if o.deal_id and _perm(user, CATS["cdeal"]["mods"]):
        dl = await db.get(crm.CRMSalesOpportunity, o.deal_id)
        if dl:
            det["groups"].append({"title": "Customer Deal", "icon": "bi-briefcase-fill", "items": [item("cdeal", dl)]})
    det["files"].insert(0, {"name": "SO (print)", "url": f"/crm/sales-orders/{o.id}/print", "kind": "print"})


async def det_pay(db, user, o, det):
    det["facts"] += [("Date", d(getattr(o, "payment_date", None) or getattr(o, "receipt_date", None))),
                     ("Amount", money(o.amount)), ("Mode", nice(o.payment_mode)), ("Reference", o.reference_no),
                     ("Verified", ("Yes — " + (o.verified_by or "") + " " + d(o.verified_at)) if o.verified else "No"),
                     ("Notes", o.notes), ("Created by", o.created_by)]
    c = await _contact_name(db, o.contact_id)
    if c is not None and _perm(user, CATS["contact"]["mods"]):
        det["groups"].append({"title": "Account", "icon": "bi-building", "items": [item("contact", c)]})


async def det_partreq(db, user, o, det):
    det["facts"] += [("Part", o.part_name), ("Category", o.part_category), ("Capacity", o.part_capacity),
                     ("Type", nice(o.request_type)), ("Make / Model", " ".join(x for x in (o.part_make, o.part_model) if x)),
                     ("Tag", o.barcode), ("Work ID", o.work_id), ("Stage", nice(o.stage)), ("Requested by", o.requested_by),
                     ("Engineer", o.engineer_name), ("Qty", f"{o.qty_requested or 0} requested · {o.qty_handed_over or 0} handed over"),
                     ("Status", nice(o.status)), ("Requested", d(o.created_at, True)),
                     ("Actioned", " ".join(x for x in (o.actioned_by, d(o.actioned_at, True)) if x))]
    if o.device_id and _perm(user, CATS["tag"]["mods"]):
        dev = await db.get(_models()["Device"], o.device_id)
        if dev:
            det["groups"].append({"title": "Tag", "icon": "bi-upc-scan", "items": [item("tag", dev)]})


async def det_part(db, user, o, det):
    det["facts"] += [("Part Code", o.part_code), ("Category", o.category), ("Make / Model", " ".join(
        x for x in (o.make, o.model) if x)), ("In Stock", o.qty_in_stock), ("Min Alert", o.min_stock_alert),
                     ("Sold", o.sold_qty), ("Crate", o.crate_number), ("Supplier", o.supplier), ("Source", o.source)]


async def det_user(db, user, o, det):
    det["facts"] += [("Username", o.username), ("Role", nice(o.role)), ("Designation", o.designation), ("Email", o.email),
                     ("WhatsApp", o.whatsapp_number), ("Reports to", o.reports_to or o.manager_username),
                     ("Entity", o.entity), ("Status", "Active" if o.status else "Inactive"),
                     ("Last login", d(o.last_login, True)), ("Created", d(o.created_at))]
    for k, f, t in (("stagemove", {"user": o.username}, "Recent stage moves"), ("sale", {"user": o.username}, "Sales"),
                    ("sdeal", {"user": o.username}, "Supplier deals"), ("cdeal", {"user": o.username}, "Customer deals"),
                    ("partreq", {"user": o.username}, "Part requests"), ("dquote", {"user": o.username}, "Quotations")):
        g = await _rel(db, user, k, f, t)
        if g and g["items"]:
            det["groups"].append(g)


async def det_ticket(db, user, o, det):
    det["facts"] += [("Ticket", o.ticket_id), ("Subject", o.subject), ("Status", nice(o.status)),
                     ("Priority", nice(o.priority)), ("Type", nice(o.ticket_type)), ("Group", o.group_name),
                     ("Raised by", o.raised_by), ("Assignee", o.assignee), ("Raised", d(o.created_at, True)),
                     ("Solved", d(o.solved_at, True)), ("Details", (o.feedback or "")[:400])]
    from models.ticket import TicketMessage, TicketAttachment
    atts = (await db.execute(select(TicketAttachment).join(TicketMessage, TicketAttachment.message_id == TicketMessage.id)
                             .where(TicketMessage.ticket_id == o.id).limit(10))).scalars().all()
    for a in atts:
        det["files"].append({"name": a.file_name or "Attachment", "url": f"/assistant/download?ref=ticketatt:{a.id}&f=path",
                             "kind": "file"})


async def det_partsgrn(db, user, o, det):
    det["facts"] += [("GRN No.", o.grn_number), ("Vendor", o.vendor_name), ("Invoice No.", o.invoice_number),
                     ("Invoice Date", d(o.invoice_date)), ("PO No.", o.po_number), ("E-Way Bill", o.eway_bill_number),
                     ("Vehicle", o.vehicle_number), ("Invoice Value", money(o.invoice_value)), ("Status", nice(o.status)),
                     ("Received", d(o.date_received)), ("Qty (PO / Invoice / Physical)",
                                                          f"{o.total_po_qty or 0} / {o.total_invoice_qty or 0} / {o.total_physical_qty or 0}")]


async def det_rental(db, user, o, det):
    det["facts"] += [("Number", o.rental_number), ("Type", nice(o.rental_type)), ("Status", nice(o.status)),
                     ("Customer", o.customer_company or o.person_name), ("Phone", o.phone),
                     ("DC No.", o.delivery_challan), ("Qty", o.total_quantity), ("Start", d(o.start_date)),
                     ("Return by", d(o.end_date)), ("Billing Entity", o.billing_entity_name)]
    det["files"] += [{"name": "Summary (print)", "url": f"/rentals/{o.id}/print", "kind": "print"}]
    if o.rental_type == "returnable":
        det["files"].append({"name": "Returnable Challan", "url": f"/rentals/{o.id}/challan", "kind": "print"})


async def det_simple(db, user, o, det):
    cols = [c.name for c in o.__table__.columns if not c.name.endswith(("_id", "_path", "_hash")) and c.name != "id"]
    for cn in cols[:16]:
        v = getattr(o, cn, None)
        if v not in (None, ""):
            det["facts"].append((cn.replace("_", " ").title(), d(v, True) if isinstance(v, (date, datetime)) else ev(v)))


async def det_workorder(db, user, o, det):
    det["facts"] += [("Work ID", o.work_id), ("Tag", o.barcode), ("Stage", (o.stage or "").upper()),
                     ("Engineer", o.assigned_name or o.assigned_username), ("Status", nice(o.status)),
                     ("Assigned", d(o.assigned_at, True)), ("Started", d(o.started_at, True)),
                     ("Completed", d(o.completed_at, True)), ("Requested by", o.requested_by_name),
                     ("Created by", o.created_by), ("Notes", o.notes)]
    if o.device_id and _perm(user, CATS["tag"]["mods"]):
        dev = await db.get(_models()["Device"], o.device_id)
        if dev:
            det["groups"].append({"title": "Tag", "icon": "bi-upc-scan", "items": [item("tag", dev)]})
    g = await _rel(db, user, "partreq", {"device": o.device_id}) if o.device_id else None
    if g:
        det["groups"].append(g)


DETAILS = {"workorder": det_workorder, "tag": det_tag, "lot": det_lot, "grn": det_grn, "sale": det_sale, "return": det_return,
           "contact": det_contact, "dealer": det_dealer, "sdeal": det_sdeal, "cdeal": det_cdeal, "quote": det_quote,
           "dquote": det_dquote, "po": det_po, "so": det_so, "spay": det_pay, "receipt": det_pay,
           "partreq": det_partreq, "part": det_part, "user": det_user, "ticket": det_ticket, "partsgrn": det_partsgrn,
           "rental": det_rental, "dealercn": det_simple, "reopen": det_simple, "partsrc": det_simple,
           "partsale": det_simple}


async def download_target(db, user, refstr, field):
    """(path, filename) for /assistant/download, after the permission check."""
    import os
    build()
    try:
        key, rid = refstr.split(":", 1)
    except ValueError:
        return None
    M = _models()
    crm = M["crm"]
    extra = {"sdealstep": (crm.CRMSourcingStep, "sdeal", ["file_path"], ["crm"]),
             "cdealstep": (crm.CRMSalesStep, "cdeal", ["file_path"], ["crm"])}
    if key == "ticketatt":
        from models.ticket import TicketAttachment
        if not _perm(user, CATS["ticket"]["mods"]):
            return None
        a = await db.get(TicketAttachment, _pk(TicketAttachment, rid))
        p = resolve_file("ticket", a.path) if a and field == "path" else None
        return (p, a.file_name or os.path.basename(p)) if p else None
    if key in extra:
        model, permkey, fields, _dirs = extra[key]
        if field not in fields or not _perm(user, CATS[permkey]["mods"]):
            return None
        o = await db.get(model, _pk(model, rid))
        p = resolve_file(permkey, getattr(o, field, None)) if o else None
        return (p, os.path.basename(p)) if p else None
    c = CATS.get(key)
    if not c or not _perm(user, c["mods"]) or field not in [f for f, _l, _k in DOC_FIELDS.get(key, [])]:
        return None
    o = await db.get(c["model"], _pk(c["model"], rid))
    if o is not None and _scope_w(key) and not (await db.execute(
            select(c["model"].id).where(c["model"].id == o.id, *_scope_w(key)))).first():
        return None
    p = resolve_file(key, getattr(o, field, None)) if o else None
    if not p:
        return None
    name = os.path.basename(p)
    name = re.sub(r"^[0-9a-f]{32}_?", "", name) or name
    return p, name


# ───────────────────────── exports ─────────────────────────
EXPORTS = {
    "tag": ("devices", [("Tag", lambda o: o.barcode), ("Make", lambda o: o.brand), ("Model", lambda o: o.model),
                        ("Serial", lambda o: o.serial_no), ("Category", lambda o: o.sub_category),
                        ("CPU", lambda o: o.cpu), ("CPU Gen", lambda o: o.generation),
                        ("RAM", lambda o: o.total_ram_size or o.ram_summary or o.ram_gb),
                        ("Storage", lambda o: o.total_hdd_size or o.hdd_summary or o.storage_gb),
                        ("Grade", lambda o: ev(o.grade)), ("Stage", lambda o: stage_label(o.current_stage)),
                        ("Entity", lambda o: o.entity), ("GRN", lambda o: o.grn_number),
                        ("Added", lambda o: d(o.created_at))]),
    "sale": ("sales_list", [("Sale No.", lambda o: o.sale_number), ("Invoice No.", lambda o: o.invoice_no),
                            ("Sold On", lambda o: d(o.sold_at)), ("Customer", lambda o: o.customer_name),
                            ("Phone", lambda o: o.customer_phone), ("State", lambda o: o.customer_state),
                            ("Sale Price", lambda o: o.sale_price), ("Payment", lambda o: o.payment_mode),
                            ("Sales Person", lambda o: o.sales_person or o.sold_by), ("Channel", lambda o: o.sale_channel),
                            ("Delivery", lambda o: o.delivery_status), ("Billing Entity", lambda o: o.company_name)]),
    "return": ("returns", [("CN No.", lambda o: o.cn_number), ("Return Date", lambda o: d(o.return_date)),
                           ("Customer", lambda o: o.customer_name), ("Type", lambda o: o.return_type),
                           ("Reason", lambda o: o.reason), ("Approval", lambda o: o.approval_status),
                           ("CN Stage", lambda o: o.cn_stage), ("Refund", lambda o: o.refund_amount)]),
    "lot": ("lots", [("Lot", lambda o: o.lot_number), ("Supplier", lambda o: o.supplier_name or o.vendor_name),
                     ("Qty", lambda o: o.qty), ("Invoice No.", lambda o: o.invoice_no),
                     ("Invoice Date", lambda o: d(o.invoice_date)), ("Purchase Date", lambda o: d(o.purchase_date)),
                     ("PO No.", lambda o: o.po_number), ("E-Way Bill", lambda o: o.e_way_bill),
                     ("Created", lambda o: d(o.created_at))]),
    "dquote": ("dealers", [("Quote No.", lambda o: o.quote_number), ("Date", lambda o: d(o.quote_date)),
                           ("Customer", lambda o: o.customer_name), ("Phone", lambda o: o.dealer_phone),
                           ("Qty", lambda o: o.total_quantity), ("Total", lambda o: o.total_price),
                           ("Status", lambda o: o.status), ("Payment", lambda o: "Done" if o.payment_verified_at else
                                                             ("Due" if o.payment_status else "")),
                           ("Expected Close", lambda o: d(o.expected_close_date)), ("Created by", lambda o: o.created_by)]),
    "quote": ("crm_sales_opp", [("Quote No.", lambda o: o.quote_number), ("Date", lambda o: d(o.quote_date)),
                                ("Valid / Close by", lambda o: d(o.valid_until)), ("Total", lambda o: o.total_amount),
                                ("Status", lambda o: o.status), ("Payment", lambda o: o.payment_status),
                                ("Created by", lambda o: o.created_by)]),
    "po": ("crm_purchase_orders", [("PO No.", lambda o: o.po_number), ("PO Date", lambda o: d(o.po_date)),
                                   ("Total", lambda o: o.total_amount), ("Status", lambda o: o.status),
                                   ("Payment", lambda o: o.payment_status), ("Verified", lambda o: "Yes" if o.verified else "No"),
                                   ("Created by", lambda o: o.created_by)]),
    "so": ("crm_sales_opp", [("SO No.", lambda o: o.so_number), ("SO Date", lambda o: d(o.so_date)),
                             ("Total", lambda o: o.total_amount), ("Status", lambda o: o.status),
                             ("Verified", lambda o: "Yes" if o.verified else "No"), ("Created by", lambda o: o.created_by)]),
    "sdeal": ("crm_sourcing", [("Deal No.", lambda o: o.deal_number), ("Title", lambda o: o.title),
                               ("Stage", lambda o: o.stage), ("Outcome", lambda o: o.outcome),
                               ("Account Manager", lambda o: o.assigned_to), ("Final Price", lambda o: o.final_price_total),
                               ("Expected Close", lambda o: d(o.expected_close_date)), ("Created", lambda o: d(o.created_at))]),
    "cdeal": ("crm_sales_opp", [("Deal No.", lambda o: o.opp_number), ("Title", lambda o: o.title),
                                ("Stage", lambda o: o.stage), ("Outcome", lambda o: o.outcome),
                                ("Account Manager", lambda o: o.assigned_to), ("Estimated Value", lambda o: o.estimated_value),
                                ("Expected Close", lambda o: d(o.expected_close_date)), ("Created", lambda o: d(o.created_at))]),
    "contact": ("crm_contacts", [("Code", lambda o: o.contact_code), ("Company", lambda o: o.company_name),
                                 ("Person", lambda o: o.contact_person), ("Type", lambda o: o.contact_type),
                                 ("Phone", lambda o: o.phone), ("GSTIN", lambda o: o.gstin), ("City", lambda o: o.city),
                                 ("State", lambda o: o.state), ("KYC", lambda o: "Verified" if o.kyc_verified else "Not verified"),
                                 ("Account Manager", lambda o: o.assigned_to)]),
    "dealer": ("dealers", [("Code", lambda o: o.dealer_code), ("Business", lambda o: o.business_name),
                           ("Person", lambda o: o.contact_person), ("Phone", lambda o: o.phone), ("City", lambda o: o.city),
                           ("State", lambda o: o.state), ("Type", lambda o: o.dealer_type), ("Status", lambda o: o.status),
                           ("Added", lambda o: d(o.created_at))]),
    "partreq": ("parts_dashboard", [("Part", lambda o: o.part_name), ("Category", lambda o: o.part_category),
                                    ("Tag", lambda o: o.barcode), ("Requested by", lambda o: o.requested_by),
                                    ("Qty", lambda o: o.qty_requested), ("Handed over", lambda o: o.qty_handed_over),
                                    ("Status", lambda o: o.status), ("Requested", lambda o: d(o.created_at))]),
    "part": ("spare_parts", [("Part Code", lambda o: o.part_code), ("Name", lambda o: o.name),
                             ("Category", lambda o: o.category), ("Make", lambda o: o.make), ("Model", lambda o: o.model),
                             ("In Stock", lambda o: o.qty_in_stock), ("Sold", lambda o: o.sold_qty)]),
    "grn": ("grn", [("GRN No.", lambda o: o.grn_number), ("Lot", lambda o: o.lot_number), ("Sender", lambda o: o.sender_name),
                    ("Invoice No.", lambda o: o.invoice_number), ("Invoice Date", lambda o: d(o.invoice_date)),
                    ("Qty", lambda o: o.quantity), ("GRN Date", lambda o: d(o.grn_date))]),
    "ticket": ("ticket_board", [("Ticket", lambda o: o.ticket_id), ("Subject", lambda o: o.subject),
                                ("Status", lambda o: o.status), ("Priority", lambda o: o.priority),
                                ("Raised by", lambda o: o.raised_by), ("Assignee", lambda o: o.assignee),
                                ("Raised", lambda o: d(o.created_at))]),
    "user": ("admin", [("Username", lambda o: o.username), ("Name", lambda o: o.full_name), ("Role", lambda o: ev(o.role)),
                       ("Email", lambda o: o.email), ("Reports to", lambda o: o.reports_to),
                       ("Status", lambda o: "Active" if o.status else "Inactive"), ("Last login", lambda o: d(o.last_login, True))]),
}
EXPORTS["workorder"] = ("workid_status", [
    ("Work ID", lambda o: o.work_id), ("Tag", lambda o: o.barcode), ("Stage", lambda o: (o.stage or "").upper()),
    ("Engineer", lambda o: o.assigned_name or o.assigned_username), ("Status", lambda o: o.status),
    ("Assigned", lambda o: d(o.assigned_at, True)), ("Started", lambda o: d(o.started_at, True)),
    ("Completed", lambda o: d(o.completed_at, True)), ("Requested by", lambda o: o.requested_by_name)])
EXPORTS["stagemove"] = ("stage_audit_log", [
    ("From", lambda o: stage_label(o.from_stage)), ("To", lambda o: stage_label(o.to_stage)),
    ("Moved by", lambda o: o.moved_by), ("Moved at", lambda o: d(o.moved_at, True)), ("Notes", lambda o: o.notes)])
EXPORT_ALIAS = {"rma": "tag", "replacement": "tag", "creditnote": "return"}


def page_exports(user, terms):
    """Pages matching the words that have their own Export / Download (from the
    Permission Matrix route list), for exports the assistant can't build itself."""
    try:
        from auth.route_actions import ROUTE_ACTIONS
    except Exception:
        return []
    from models.role_permissions import has_perm
    role = role_of(user)
    out = []
    for pg in pages_for(user, terms):
        base = pg["url"].rstrip("/")
        has = any(m == "GET" and (path == base or path.startswith(base + "/")) and v and v[1] == "export"
                  for (m, path), v in ROUTE_ACTIONS.items() if v)
        mods = {v[0] if isinstance(v[0], str) else v[0][0] for (m, path), v in ROUTE_ACTIONS.items()
                if v and m == "GET" and (path == base or path.startswith(base + "/")) and v[1] == "export"}
        if has and (role == "admin" or any(has_perm(role, mm, "export") for mm in mods)):
            out.append({"name": f"{pg['label']} — open page & use its Export", "url": pg["url"]})
    return out[:4]


def can_export(user, key):
    build()
    if key not in EXPORTS:
        return False
    mod = EXPORTS[key][0]
    if mod == "admin":
        return role_of(user) == "admin"
    from models.role_permissions import has_perm
    return _perm(user, CATS[key]["mods"]) and (role_of(user) == "admin" or has_perm(role_of(user), mod, "export")
                                              or any(has_perm(role_of(user), m, "export") for m in CATS[key]["mods"]))


def export_form(user, p):
    keys = [EXPORT_ALIAS.get(k, k) for k in p["cats"]] or []
    if p.get("special") == "productivity":
        keys = keys or ["workorder"]
    keys = [k for k in dict.fromkeys(keys) if k in EXPORTS]
    allowed = [k for k in EXPORTS if can_export(user, k)]
    links = page_exports(user, (p.get("terms") or []) + (["productivity"] if p.get("special") == "productivity" else []))
    if links and not keys:   # "export lot estimation" → that page's own export
        return {"text": "That page has its own Export with its filters — open it here:", "links": links}
    if not allowed:
        return {"text": DENY + " (export)", "deny": True, "links": links}
    if links:   # the words named a page — they aren't a name filter
        p = dict(p, terms=[])
    key = next((k for k in keys if k in allowed), None)
    if keys and not key:
        return {"text": DENY + f" (export {CATS[keys[0]]['label'].lower()})", "deny": True}
    from models.device import STAGE_LABELS
    a, b = p["date"] or (None, None)
    fields = [{"name": "cat", "label": "What to export", "type": "select", "value": key or allowed[0],
               "options": [[k, CATS[k]["label"]] for k in allowed]},
              {"name": "date_from", "label": "From", "type": "date", "value": a.isoformat() if a else ""},
              {"name": "date_to", "label": "To", "type": "date", "value": b.isoformat() if b else ""},
              {"name": "status", "label": "Status (optional)", "type": "text", "value": p.get("status") or ""},
              {"name": "q", "label": "Name / words (optional)", "type": "text", "value": " ".join(p.get("terms") or [])},
              {"name": "stage", "label": "Stage (tags)", "type": "select", "value": ev(p["stage"]) if p.get("stage") is not None else "",
               "options": [["", "Any stage"]] + [[ev(k), v] for k, v in STAGE_LABELS.items()], "only": "tag"},
              {"name": "make", "label": "Make (tags)", "type": "text", "value": p.get("make") or "", "only": "tag"}]
    return {"text": ("That page has its own Export (button below) — or set filters here for a quick CSV."
                     if links else "Set the filters and click Download — the file comes as CSV (opens in Excel)."),
            "form": {"action": "/assistant/export", "fields": fields, "submit": "Download CSV"}, "links": links}


def _pub(f):
    return {k: v for k, v in (f or {}).items() if not str(k).startswith("_")}


def table_ref(key, p, user=None):
    """What a card's "Show all" / "Download" buttons need: list + the question's filters."""
    return {"cat": key, "filters": dict(_carry(p), **_pub(p.get("_filters"))),
            "dl": bool(user) and can_export(user, EXPORT_ALIAS.get(key, key))}


async def table_rows(db, user, key, f, limit=1000):
    """Rows for the "Show all" window: same filters as the chat answer, export columns when the list has them."""
    c = CATS[key]
    objs = await export_rows(db, user, key, f, limit=limit, objs_only=True)
    ek = EXPORT_ALIAS.get(key, key)
    if ek in EXPORTS:
        cols = EXPORTS[ek][1]
        head = [h for h, _f in cols]
        rows = [{"cells": [("" if v is None else str(ev(v))) for v in (fn(o) for _h, fn in cols)], "url": c["url"](o)} for o in objs]
    else:
        head = ["Item", "Details", "Status"]
        rows = []
        for o in objs:
            it = item(key, o)
            rows.append({"cells": [it["label"], it["sub"], it["badge"]], "url": it["url"]})
    return head, rows


async def export_rows(db, user, key, f, limit=50000, objs_only=False):
    c = CATS[key]
    from models.device import DeviceStage
    p = {"terms": [t for t in (f.get("q") or "").lower().split() if t], "status": (f.get("status") or "").lower() or None,
         "date": None, "stage": None, "make": f.get("make") or None, "include_all": f.get("all") == "1"}
    try:
        a = date.fromisoformat(f["date_from"]) if f.get("date_from") else None
        b = date.fromisoformat(f["date_to"]) if f.get("date_to") else None
    except ValueError:
        a = b = None
    if a or b:
        p["date"] = (a or date(2000, 1, 1), b or app_now().date())
    if f.get("stage") and key == "tag":
        try:
            p["stage"] = DeviceStage(f["stage"])
        except ValueError:
            pass
    fk = {k: v for k, v in f.items() if k in (c.get("fk") or {}) and k != "stage" or (k == "stage" and key != "tag" and k in (c.get("fk") or {}))}
    fk.update({k: v for k, v in f.items() if k in SPEC_KEYS})
    if fk.get("user") and fk["user"] == getattr(user, "username", None):   # "my …" export
        fk.update(_uid=str(user.id), _fname=user.full_name or "")
    w = _where(c, p, fk)
    rows = (await db.execute(select(c["model"]).where(*w).order_by(_order(c, fk)).limit(limit))).scalars().all()
    if objs_only:
        return rows
    cols = EXPORTS[key][1]
    return [h for h, _f in cols], [[("" if v is None else ev(v)) for v in (fn(o) for _h, fn in cols)] for o in rows]
