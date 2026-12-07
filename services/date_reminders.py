"""Date reminders (2026-12-08, Pankaj).

Expected Close / Delivery dates on Supplier Deals, Customer Deals, Purchase
Orders, Quotations (CRM + dealer) and Sales Orders. A date counts as due at
11:59 PM that day (app time). The person who created the record and the person
assigned to it get a toast 24 hours before, at 12 hours, then every hour in the
last 12 hours; nothing once the date has passed. Clicking the toast opens a
pop-up that extends the date (future dates only).

Each reminder carries a `slot` ("24", then "12", "11" … "1"): the browser shows
each slot once per record and date, so a page load or poll never repeats one.
"""
import math
from datetime import date, datetime, time, timedelta

from sqlalchemy import or_, select

from utils.timezone import app_now

# kind -> how to read and write it. `field` is the date column, `who` the user
# columns that get the reminder, `open` the filter for records still in play.
KINDS = {
    "supplier_deal": {"label": "Supplier Deal", "date_label": "Expected Close Date", "module": "crm_sourcing"},
    "customer_deal": {"label": "Customer Deal", "date_label": "Expected Close Date", "module": "crm_sales_opp"},
    "purchase_order": {"label": "Purchase Order", "date_label": "Expected Delivery Date", "module": "crm_purchase_orders"},
    "crm_quote": {"label": "Quotation", "date_label": "Expected Close Date", "module": "crm_quotes"},
    "dealer_quote": {"label": "Quotation", "date_label": "Expected Close Date", "module": ("dealers", "quotations")},
    "sales_order": {"label": "Sales Order", "date_label": "Expected Delivery Date", "module": "crm_sales_opp"},
}


def _spec(kind):
    """(model, date column name, user columns, open-filter fn, number attr, link fmt)."""
    from models.crm import CRMSourcingDeal, CRMSalesOpportunity, CRMPurchaseOrder, CRMQuote, CRMSalesOrder
    from models.dealer_quotation import DealerQuotation
    return {
        "supplier_deal": (CRMSourcingDeal, "expected_close_date", ("created_by", "assigned_to"),
                          lambda M: M.stage.notin_(("won", "lost", "closed")), "deal_number", "/crm/sourcing/{id}"),
        "customer_deal": (CRMSalesOpportunity, "expected_close_date", ("created_by", "assigned_to"),
                          lambda M: M.stage.notin_(("won", "lost", "closed")), "opp_number", "/crm/sales/{id}"),
        "purchase_order": (CRMPurchaseOrder, "expected_delivery_date", ("created_by",),
                           lambda M: M.status.notin_(("received", "cancelled")), "po_number", "/crm/purchase-orders/{id}"),
        "crm_quote": (CRMQuote, "valid_until", ("created_by",),
                      lambda M: M.status.notin_(("approved", "accepted", "rejected", "expired")), "quote_number", "/crm/quotes/{id}"),
        "dealer_quote": (DealerQuotation, "expected_close_date", ("created_by",),
                         lambda M: M.status.in_(("added", "negotiation")), "quote_number", "/dealer-quotations/{id}"),
        "sales_order": (CRMSalesOrder, "expected_delivery_date", ("created_by",),
                        lambda M: M.status == "open", "so_number", "/crm/sales-orders/{id}"),
    }[kind]


def due_at(d: date) -> datetime:
    return datetime.combine(d, time(23, 59, 59))


def slot_for(d: date, now: datetime):
    """'24' (12–24 h left), '12' … '1' (hours left, rounded up), None otherwise."""
    left = (due_at(d) - now).total_seconds() / 3600
    if left <= 0 or left > 24:
        return None
    return "24" if left > 12 else str(max(1, math.ceil(left)))


async def _party_names(db, rows, kind):
    """Account / dealer name per record id, for the toast and the pop-up."""
    from models.crm import CRMContact
    from models.dealers import Dealer
    if kind == "dealer_quote":
        return {str(r.id): r.customer_name or "" for r in rows}
    ids = {r.contact_id for r in rows if getattr(r, "contact_id", None)}
    if not ids:
        return {}
    names = {c.id: c.company_name for c in (await db.execute(
        select(CRMContact).where(CRMContact.id.in_(ids)))).scalars().all()}
    return {str(r.id): names.get(r.contact_id, "") for r in rows}


def _item(kind, r, field, num, link, party):
    k = KINDS[kind]
    d = getattr(r, field)
    return {
        "kind": kind, "id": str(r.id), "label": k["label"], "date_label": k["date_label"],
        "number": getattr(r, num) or "", "title": getattr(r, "title", "") or "",
        "party": party.get(str(r.id), ""),
        "status": (getattr(r, "stage", None) or getattr(r, "status", None) or "").replace("_", " ").title(),
        "date": d.isoformat() if d else "", "date_text": d.strftime("%d-%m-%Y") if d else "—",
        "link": link.format(id=r.id),
        "owner": getattr(r, "assigned_to", None) or getattr(r, "created_by", None) or "",
    }


async def due_for(db, username: str) -> list[dict]:
    """Reminders due now for this user (records they created or are assigned to)."""
    now = app_now()
    today = now.date()
    out = []
    for kind in KINDS:
        M, field, who, is_open, num, link = _spec(kind)
        col = getattr(M, field)
        q = select(M).where(col.isnot(None), col >= today, col <= today + timedelta(days=1), is_open(M),
                            or_(*[getattr(M, w) == username for w in who]))
        if hasattr(M, "is_trashed"):
            q = q.where(M.is_trashed.isnot(True))
        rows = [r for r in (await db.execute(q)).scalars().all() if slot_for(getattr(r, field), now)]
        if not rows:
            continue
        party = await _party_names(db, rows, kind)
        for r in rows:
            it = _item(kind, r, field, num, link, party)
            it["slot"] = slot_for(getattr(r, field), now)
            hrs = (due_at(getattr(r, field)) - now).total_seconds() / 3600
            it["left_text"] = f"{math.ceil(hrs)} hour{'s' if math.ceil(hrs) != 1 else ''}"
            out.append(it)
    out.sort(key=lambda x: x["date"])
    return out


async def get_one(db, kind: str, rid: str):
    """(record, item dict) or (None, None)."""
    import uuid
    if kind not in KINDS:
        return None, None
    try:
        uid = uuid.UUID(str(rid))
    except ValueError:
        return None, None
    M, field, _who, _open, num, link = _spec(kind)
    r = (await db.execute(select(M).where(M.id == uid))).scalar_one_or_none()
    if not r:
        return None, None
    return r, _item(kind, r, field, num, link, await _party_names(db, [r], kind))


def date_field(kind: str) -> str:
    return _spec(kind)[1]
