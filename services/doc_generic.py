"""Tax-Invoice-style print page for Quotations, Purchase Orders and Sales Orders
(2026-12-10, Pankaj): CRM (Procurement) Quotation, Telecaller (Dealer)
Quotation, Procurement Purchase Order and Procurement Sales Order print in the
same layout as the Tax Invoice — entity header with logo and barcode, Details /
Bill To / Ship To columns, line items with per-line CGST + SGST or IGST, the
Grand Total as the table's last row, and the bank details + period box.

Amounts on these records are GST-inclusive, the same rule as the Tax Invoice:
the recorded total stays the Grand Total and the taxable value and GST are
worked out of it (same state = CGST + SGST, other state = IGST)."""
from decimal import Decimal, ROUND_HALF_UP

_P = Decimal("0.01")


def _d(v) -> Decimal:
    try:
        return Decimal(str(v or 0))
    except Exception:
        return Decimal(0)


async def build_doc(db, *, title: str, code: str, company: dict, details: dict,
                    bill_to: dict, ship_to: dict | None, lines: list, party_state: str | None,
                    period: dict | None = None, notes: list | None = None, declare: str = "",
                    back_url: str = "", back_label: str = "Back", show_price: bool = True,
                    third: dict | None = None, policy_key: str = "", sections: list | None = None) -> dict:
    """lines: [{name, small, hsn, qty, total}] — total is the line's GST-inclusive amount.
    details: {heading, number, rows: [(label, value)]}; bill_to / ship_to / third:
    {heading, name, lines: [str]}. Returns the template context for docs/generic.html."""
    from routers.invoices import _compute_gst, _fetch_gst_rates
    from utils.tax_lines import split_tax
    intra, inter = await _fetch_gst_rates(db)
    grand = sum(_d(l.get("total")) for l in lines)
    cstate = (company.get("state") or "").strip()
    gst = _compute_gst(float(grand), cstate, (party_state or "").strip() or cstate,
                       intra_rate=intra, inter_rate=inter) if lines else None
    items = []
    if gst:
        rate = _d(intra if gst["intra_state"] else inter)
        want = _d(gst["taxable"])
        run = Decimal(0)
        for n, l in enumerate(lines):
            if n == len(lines) - 1:
                t = want - run
            else:
                t = (_d(l.get("total")) / (1 + rate / 100)).quantize(_P, rounding=ROUND_HALF_UP)
            run += t
            q = int(l.get("qty") or 0) or 1
            items.append(dict(l, taxable=float(t), price=float((t / q).quantize(_P, rounding=ROUND_HALF_UP)),
                              qty=int(l.get("qty") or 0)))
        tx, totals = split_tax([i["taxable"] for i in items], gst, [l.get("total") for l in lines])
        for i, r in zip(items, tx):
            i["tax"] = r
    else:
        totals = {}
    brand = {"logo_url": "", "payment_terms": "", "bank": {}}
    try:
        from services.company_branding import branding
        brand = await branding(db, company.get("id"), inline=True) if company.get("id") else brand
    except Exception:
        pass
    policy = None
    if policy_key:
        from routers.terms_conditions import doc_policy
        policy = await doc_policy(db, policy_key)
    return {"doc": {
        "policy": policy,
        "sections": [(h, t) for h, t in (sections or []) if t and str(t).strip()],
        "title": title, "code": code, "company": company, "brand": brand,
        "details": details, "bill_to": bill_to, "ship_to": ship_to or dict(bill_to, heading="Ship To"),
        "third": third, "items": items, "gst": gst, "totals": totals,
        "qty_total": sum(int(i.get("qty") or 0) for i in items),
        "period": period, "notes": [n for n in (notes or []) if n and str(n).strip()],
        "declare": declare, "back_url": back_url, "back_label": back_label, "show_price": show_price,
    }}


def party_lines(*, attn=None, gstin=None, address=None, city=None, state=None, pincode=None,
                phone=None, email=None) -> list:
    """Address block lines for Bill To / Ship To."""
    out = []
    if gstin:
        out.append(f"GSTIN: {gstin}")
    if attn:
        out.append(f"Attn: {attn}")
    if address:
        out.append(address)
    place = ", ".join(x for x in [city, state] if x)
    if pincode:
        place = f"{place} - {pincode}" if place else str(pincode)
    if place:
        out.append(place)
    if phone:
        out.append(f"Phone: {phone}")
    if email:
        out.append(email)
    return out


def ship_block(rec, bill: dict) -> dict:
    """Ship To column for a document: the record's separate shipping address
    when Different Ship Address was picked, else Bill To without the Attn line."""
    if rec is not None and getattr(rec, "ship_to_different", False) and getattr(rec, "ship_address", None):
        return dict(heading="Ship To", name=bill.get("name"),
                    lines=party_lines(address=rec.ship_address, city=getattr(rec, "ship_city", None),
                                      state=getattr(rec, "ship_state", None)))
    return dict(bill, heading="Ship To", lines=[l for l in bill.get("lines", []) if not str(l).startswith("Attn:")])
