# routers/invoices.py
"""Sale Invoice — printable HTML with GST breakdown."""
from utils.price_export import price_export_block as _price_block   # Pricing Export (2026-11-03)
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from templates_config import templates
from database import get_db
from auth.dependencies import get_current_user
from models.user import User, UserRole
from models.sales import Sale
from models.device import Device
from models.lot import Lot
from routers.settings import get_company_settings

router = APIRouter(prefix="/invoices", tags=["invoices"])


async def _sale_company(db: AsyncSession, sale: Sale) -> dict:
    """Company details for a sale's Tax Invoice / Delivery Challan — LIVE from
    Company Setting (2026-10-22, on request): the sale's own company row is read
    at print time, so an edit in Company Setting shows on every invoice, past
    ones included. Falls back to the copy saved on the sale only when that
    company row no longer exists, and to the default company for very old
    sales that have neither."""
    if sale.company_id:
        from models.company import Company
        company = await db.get(Company, sale.company_id)
        if company:
            return await get_company_settings(db, str(company.id))
    return _sale_company_snapshot(sale) or await get_company_settings(db)


def _sale_company_snapshot(sale: Sale) -> dict | None:
    """The company details copied onto this Sale at creation time (see
    routers/sales.py create_sale). Since 2026-10-22 only a FALLBACK for
    _sale_company (above), which reads Company Setting live: used when the
    sale's company row no longer exists.
    Returns None for a sale recorded before this column existed (no
    snapshot), so the caller can fall back to get_company_settings' live
    "oldest active company" default for those older rows only."""
    if not sale.company_name and not sale.company_gstin:
        return None
    return {
        "name": sale.company_name or "", "address": sale.company_address or "",
        "gstin": sale.company_gstin or "", "state": sale.company_state or "",
        "state_code": sale.company_state_code or "", "phone": sale.company_phone or "",
        "email": sale.company_email or "",
    }


def _compute_gst(
    sale_price: float,
    company_state: str,
    customer_state: str = "Delhi",
    intra_rate: float = 18.0,
    inter_rate: float = 18.0,
) -> dict:
    """Back-calculate GST from inclusive price. Intra-state = CGST+SGST, inter-state = IGST.
    Rates are configurable via CostConfig (gst_rate_intra / gst_rate_inter); default 18%."""
    intra = (customer_state or "Delhi").strip().lower() == company_state.strip().lower()
    if intra:
        taxable = round(sale_price / (1 + intra_rate / 100), 2)
        gst_total = round(sale_price - taxable, 2)
        half = round(gst_total / 2, 2)
        return {
            "taxable": taxable,
            "cgst_rate": intra_rate / 2, "cgst": half,
            "sgst_rate": intra_rate / 2, "sgst": gst_total - half,
            "igst_rate": 0.0, "igst": 0.0,
            "gst_total": gst_total, "grand_total": sale_price, "intra_state": True,
        }
    taxable_inter = round(sale_price / (1 + inter_rate / 100), 2)
    igst = round(sale_price - taxable_inter, 2)
    return {
        "taxable": taxable_inter,
        "cgst_rate": 0.0, "cgst": 0.0,
        "sgst_rate": 0.0, "sgst": 0.0,
        "igst_rate": inter_rate, "igst": igst,
        "gst_total": igst, "grand_total": sale_price, "intra_state": False,
    }


async def _fetch_gst_rates(db: AsyncSession) -> tuple[float, float]:
    """Fetch GST rates from CostConfig; fall back to 18% if not configured."""
    from models.cost_config import CostConfig
    from sqlalchemy import select as _sel
    intra_row = (await db.execute(
        _sel(CostConfig).where(CostConfig.key == "gst_rate_intra")
    )).scalar_one_or_none()
    inter_row = (await db.execute(
        _sel(CostConfig).where(CostConfig.key == "gst_rate_inter")
    )).scalar_one_or_none()
    intra_pct = float(intra_row.value) if intra_row else 18.0
    inter_pct = float(inter_row.value) if inter_row else 18.0
    return intra_pct, inter_pct


@router.get("/print/{sale_id}", response_class=HTMLResponse)
async def print_invoice(
    request: Request,
    sale_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # Pricing View (2026-11-03): this page is all amounts — not shown without it.
    from utils.price_export import price_view_block as _pvb
    _pvblk = _pvb(current_user, "sales_list", "/sales")
    if _pvblk is not None:
        return _pvblk
    _blk = _price_block(current_user, 'sales_list', f"/sales/{sale_id}")   # Pricing Export (2026-11-03)
    if _blk is not None:
        return _blk
    group = await _invoice_group(db, sale_id)
    if not group:
        return RedirectResponse(url="/sales?error=Sale+not+found", status_code=302)
    sale, device = group[0]["sale"], group[0]["device"]
    for g in group:
        if str(g["sale"].id) == str(sale_id):
            sale, device = g["sale"], g["device"]

    company = await _sale_company(db, sale)
    gst_intra_pct, gst_inter_pct = await _fetch_gst_rates(db)
    # Every tag on this Invoice Number is a line (2026-12-01, Pankaj), then the
    # adapters as one last line. Device + Adapter prices (GST-inclusive, like
    # the Unit Price) = invoice total; Taxable and GST are worked out of it.
    adp_qty = sum(int(g["sale"].adapter_qty or 0) for g in group)
    adp_total = sum(float(g["sale"].adapter_total or 0) for g in group if int(g["sale"].adapter_qty or 0) > 0)
    dev_total = sum(float(g["sale"].sale_price or 0) for g in group)
    gst        = _compute_gst(
        dev_total + adp_total, company["state"],
        getattr(sale, "customer_state", None) or "Delhi",
        intra_rate=gst_intra_pct, inter_rate=gst_inter_pct,
    )
    rate = (gst_intra_pct if gst["intra_state"] else gst_inter_pct) or 0
    items = [{"sale": g["sale"], "device": g["device"],
              "taxable": round(float(g["sale"].sale_price or 0) / (1 + rate / 100), 2)} for g in group]
    adapter = None
    if adp_qty > 0:
        adp_taxable = round(adp_total / (1 + rate / 100), 2)
        adapter = {"qty": adp_qty, "taxable": adp_taxable, "rate": round(adp_taxable / adp_qty, 2)}
    # Lines add up to the Taxable Amount exactly (rounding goes on the last tag).
    if items:
        rest = round(gst["taxable"] - (adapter["taxable"] if adapter else 0) - sum(i["taxable"] for i in items[:-1]), 2)
        items[-1]["taxable"] = rest
    # Main invoice lines (2026-12-15, Pankaj): tags of the same Brand + Model
    # at the same price are one line with a Qty, so a big invoice stays short.
    # Each tag's details go in the Annexure after the invoice.
    groups, _order = {}, []
    for it in items:
        d = it["device"]
        key = ((d.brand or "").strip(), (d.model or "").strip(), float(it["sale"].sale_price or 0))
        if key not in groups:
            groups[key] = {"brand": key[0], "model": key[1], "qty": 0, "taxable": 0.0, "gross": 0.0}
            _order.append(key)
        g = groups[key]
        g["qty"] += 1
        g["taxable"] = round(g["taxable"] + it["taxable"], 2)
        g["gross"] = round(g["gross"] + float(it["sale"].sale_price or 0), 2)
    glines = [groups[k] for k in _order]
    for g in glines:
        g["rate"] = round(g["taxable"] / g["qty"], 2) if g["qty"] else 0
    lines = {"items": items, "groups": glines, "adapter": adapter,
             "device_taxable": items[0]["taxable"] if items else 0}
    # Per-line GST columns + totals row (2026-12-10, Pankaj), on the grouped lines.
    from utils.tax_lines import split_tax
    _tx, lines["tax_totals"] = split_tax([g["taxable"] for g in glines] + ([adapter["taxable"]] if adapter else []), gst,
                                         [g["gross"] for g in glines] + ([adp_total] if adapter else []))
    for _i, _r in zip(glines + ([adapter] if adapter else []), _tx):
        _i["tax"] = _r
    lines["qty_total"] = len(items) + (adapter["qty"] if adapter else 0)
    invoice_no = getattr(sale, "invoice_no", None) or sale.sale_number

    return templates.TemplateResponse("invoices/print.html", {
        "request": request, "current_user": current_user,
        "sale": sale, "device": device, "lot": None,
        "company": company, "invoice_no": invoice_no, "gst": gst, "lines": lines,
        "policy": await __import__("routers.terms_conditions", fromlist=["x"]).doc_policy(db, "tax_invoice"),
        "period": __import__("utils.doc_period", fromlist=["x"]).sale_period([g["sale"] for g in group]),
        "brand": await _brand(db, company.get("id") or sale.company_id),
    })


def invoice_barcode_svg(value: str) -> str:
    """Code128 of the Invoice Number (2026-12-02) — utils.doc_barcode.barcode_svg."""
    from utils.doc_barcode import barcode_svg
    return barcode_svg(value)


def _can_open_sales(user) -> bool:
    """Same gate as the Sales list (routers/sales.py `allowed`): admin / sales /
    sales_manager / telecaller, custom roles, or a Module Permission grant."""
    from models.user import UserRole
    from auth.dependencies import _matrix_grants_path
    role = user.role
    if role in (UserRole.admin, UserRole.sales, UserRole.sales_manager, UserRole.telecaller):
        return True
    rv = getattr(role, "value", None) or str(role)
    if rv not in {r.value for r in UserRole}:
        return True
    return bool(_matrix_grants_path(rv, "/sales"))


@router.get("/api/by-number")
async def invoice_by_number(q: str = "", db: AsyncSession = Depends(get_db),
                            current_user: User = Depends(get_current_user)):
    """Top bar search / scan of a document barcode (2026-12-02/03, Pankaj).

    Tax Invoice and Delivery Challan carry the Invoice Number; Rental Summary,
    Returnable Summary and Returnable Challan carry the Rental Number. A match
    returns the document's details, links to its printed documents and every
    tag on it, for the Document modal. {"found": false} when nothing matches,
    and for a role that can't open Sales (invoices) / Rentals (rentals)."""
    num = (q or "").strip()
    if len(num) < 3:
        return JSONResponse({"found": False})
    from models.device import STAGE_LABELS

    def _stage(d):
        st = d.current_stage if d is not None else None
        return STAGE_LABELS.get(st, getattr(st, "value", st) or "") if st is not None else ""

    if _can_open_sales(current_user):
        rows = (await db.execute(
            select(Sale, Device).join(Device, Sale.device_id == Device.id)
            .where(func.upper(func.trim(Sale.invoice_no)) == num.upper())
            .order_by(Sale.sale_number))).all()
        if rows:
            first = rows[0][0]
            ent = ""
            if first.company_id:
                from models.company import Company
                c = await db.get(Company, first.company_id)
                ent = (getattr(c, "company_name", "") or "") if c else ""
            tags = [{"barcode": d.barcode, "brand": d.brand or "", "model": d.model or "",
                     "sale_number": s_.sale_number, "stage": _stage(d),
                     "sold_at": s_.sold_at.strftime("%d-%m-%Y") if s_.sold_at else "",
                     "customer": s_.customer_name or ""} for s_, d in rows]
            inv = (first.invoice_no or "").strip()
            info = [("Customer", first.customer_name or "Walk-in Customer"), ("Phone", first.customer_phone or ""),
                    ("State", first.customer_state or ""),
                    ("Invoice Date", first.sold_at.strftime("%d-%m-%Y") if first.sold_at else ""),
                    ("Billing Entity", ent), ("Payment", (first.payment_mode or "").upper()),
                    ("Transport", (first.transport_mode or "").replace("_", " ").title())]
            return JSONResponse({
                "found": True, "kind": "invoice", "label": "Invoice", "title": "Tax Invoice / Delivery Challan",
                "number": inv, "invoice_no": inv, "customer": first.customer_name or "", "sale_id": str(first.id),
                "info": [[k, v] for k, v in info if v],
                "docs": [["Tax Invoice", f"/invoices/print/{first.id}"], ["Delivery Challan", f"/invoices/waybill/{first.id}"]],
                "columns": ["Sale No.", "Sold On"], "count": len(tags), "tags": tags})

    from models.role_permissions import has_perm
    role = getattr(current_user.role, "value", None) or str(current_user.role)
    if has_perm(role, "rentals", "enable"):
        from models.rental import RentalRecord, RentalItem
        r = (await db.execute(select(RentalRecord).where(
            func.upper(func.trim(RentalRecord.rental_number)) == num.upper()))).scalars().first()
        if r is not None:
            from models.rental import RENTAL_STATUSES
            from routers.rentals import _duration_text
            items = (await db.execute(
                select(RentalItem, Device).outerjoin(Device, RentalItem.device_id == Device.id)
                .where(RentalItem.rental_id == r.id).order_by(RentalItem.barcode))).all()
            ret = (r.rental_type or "rental") == "returnable"
            name = "Returnable" if ret else "Rental"
            tags = [{"barcode": it.barcode, "brand": it.make or "", "model": it.model or "",
                     "sale_number": it.grade or "", "sold_at": " · ".join(x for x in (it.ram, it.storage) if x),
                     "stage": _stage(d), "customer": ""} for it, d in items]
            cust = r.customer_company or r.person_name or ""
            info = [("Customer", cust), ("Person", r.person_name if r.customer_company else ""), ("Phone", r.phone or ""),
                    ("City", ", ".join(x for x in (r.city, r.state) if x)),
                    ("Start", r.start_date.strftime("%d-%m-%Y") if r.start_date else ""),
                    ("Return By", r.end_date.strftime("%d-%m-%Y") if r.end_date else ""),
                    ("Duration", _duration_text(r)), ("Status", dict(RENTAL_STATUSES).get(r.status, r.status or "")),
                    ("DC No.", r.delivery_challan or ""), ("Billing Entity", r.billing_entity_name or "")]
            docs = [[f"{name} Summary", f"/rentals/{r.id}/print"]]
            if ret:
                docs.append(["Returnable Challan", f"/rentals/{r.id}/challan"])
            docs.append([f"Open {name}", f"/rentals/{r.id}"])
            return JSONResponse({
                "found": True, "kind": "returnable" if ret else "rental", "label": name,
                "title": f"{name} Summary" + (" / Returnable Challan" if ret else ""),
                "number": r.rental_number, "invoice_no": r.rental_number, "customer": cust, "rental_id": str(r.id),
                "info": [[k, v] for k, v in info if v], "docs": docs,
                "columns": ["Grade", "RAM · Storage"], "count": len(tags), "tags": tags})

    # Block / Hold Tags (2026-12-04, Pankaj): the Block ID printed on the
    # block's barcode label (e.g. 01102026-SHELF-0001) opens the same modal —
    # the block's details, its label and every tag in it with its status.
    if has_perm(role, "block_tags", "enable"):
        from models.block_tags import BlockRecord, BlockRecordItem, BLOCK_ITEM_STATUS_LABELS
        b = (await db.execute(select(BlockRecord).where(
            func.upper(func.trim(BlockRecord.block_id)) == num.upper()))).scalars().first()
        if b is not None:
            items = (await db.execute(
                select(BlockRecordItem, Device).outerjoin(Device, BlockRecordItem.device_id == Device.id)
                .where(BlockRecordItem.block_record_id == b.id).order_by(BlockRecordItem.barcode))).all()
            users = {}
            for uid in {b.block_for_user_id, b.created_by_user_id} - {None}:
                u = await db.get(User, uid)
                users[uid] = (u.full_name or u.username) if u else ""
            tags = [{"barcode": it.barcode, "brand": (d.brand if d else "") or "", "model": it.model or (d.model if d else "") or "",
                     "sale_number": BLOCK_ITEM_STATUS_LABELS.get(it.status, getattr(it.status, "value", it.status) or ""),
                     "sold_at": " · ".join(x for x in ((f"{it.ram_gb} GB" if it.ram_gb else ""),
                                                       (f"{it.storage_gb} GB" if it.storage_gb else "")) if x),
                     "stage": _stage(d), "customer": ""} for it, d in items]
            held = sum(1 for it, _d in items if getattr(it.status, "value", it.status) == "blocked")
            info = [("Block Date", b.block_date.strftime("%d-%m-%Y") if b.block_date else ""),
                    ("Container", str(b.container_label or "")), ("Box", b.box_number or ""),
                    ("Location", b.location_zone_label if b.location_zone else ""),
                    ("Block For", users.get(b.block_for_user_id, "")), ("Customer", b.customer_name or ""),
                    ("Blocked / Total", f"{held} / {len(items)}"), ("Created By", users.get(b.created_by_user_id, ""))]
            return JSONResponse({
                "found": True, "kind": "block", "label": "Block / Hold", "title": "Block / Hold Tags",
                "number": b.block_id, "invoice_no": b.block_id, "customer": b.customer_name or "",
                "block_id": str(b.id), "info": [[k, v] for k, v in info if v],
                "docs": [["Barcode Label", f"/block-tags/{b.id}/barcode?inline=1"],
                         ["Open Block / Hold Tags", f"/block-tags?q={b.block_id}"]],
                "columns": ["Status", "RAM · Storage"], "count": len(tags), "tags": tags})

    # Quotations, Purchase Orders and Sales Orders (2026-12-11, Pankaj): the
    # number printed as the barcode on their PDF opens the same modal — the
    # document's details, its line items and a button for the printed copy.
    def _amt(v):
        try:
            return f"₹{float(v or 0):,.2f}"
        except (TypeError, ValueError):
            return ""

    def _d(v):
        return v.strftime("%d-%m-%Y") if v else ""

    def _doc(kind, label, title, number, info, docs, lines):
        return JSONResponse({
            "found": True, "kind": kind, "label": label, "title": title,
            "number": number, "invoice_no": number, "customer": next((v for k, v in info if k in ("Dealer", "Customer", "Supplier") and v), ""),
            "info": [[k, v] for k, v in info if v], "docs": docs,
            "lines": lines, "count": len(lines), "count_word": "item", "tags": []})

    def _spec(*parts):
        return " · ".join(str(x) for x in parts if x)

    # Telecaller Quotation (QTN-…)
    if has_perm(role, "quotations", "enable") or has_perm(role, "dealers", "enable"):
        from models.dealer_quotation import DealerQuotation, DealerQuotationItem
        dq = (await db.execute(select(DealerQuotation).where(
            func.upper(func.trim(DealerQuotation.quote_number)) == num.upper()))).scalars().first()
        if dq is not None:
            ok = True
            if current_user.role == UserRole.telecaller:     # own dealers only, like the Dealers page
                from models.dealers import Dealer
                owner = (await db.execute(select(Dealer.assigned_to).where(Dealer.id == dq.dealer_id))).scalar_one_or_none()
                ok = current_user.username in (owner, dq.created_by)
            if ok:
                its = (await db.execute(select(DealerQuotationItem).where(DealerQuotationItem.quotation_id == dq.id)
                                        .order_by(DealerQuotationItem.sort_order))).scalars().all()
                lines = [{"name": it.product_name or "", "detail": _spec(it.device_category, it.cpu, it.cpu_gen, it.ram, it.storage, it.grade),
                          "qty": it.quantity or 0, "price": _amt(it.unit_price), "total": _amt(it.total_price)} for it in its]
                return _doc("quote", "Telecaller Quotation", "Quotation", dq.quote_number,
                            [("Dealer", dq.customer_name or ""), ("Phone", dq.dealer_phone or ""),
                             ("Date", _d(dq.quote_date)), ("Status", (dq.status or "").title()),
                             ("Payment", (dq.payment_status or "").title()), ("Total", _amt(dq.total_price)),
                             ("Created By", dq.created_by or "")],
                            [["Quotation PDF", f"/dealer-quotations/{dq.id}/print"],
                             ["Open Quotation", f"/dealer-quotations/{dq.id}"]], lines)

    from models.crm import CRMQuote, CRMQuoteItem, CRMContact, CRMPurchaseOrder, CRMPOLineItem, CRMSalesOrder, CRMSalesOrderItem

    async def _contact(cid):
        if not cid:
            return ""
        return (await db.execute(select(CRMContact.company_name).where(CRMContact.id == cid))).scalar_one_or_none() or ""

    # Procurement Quotation and Sales Order (Buyer Deals access)
    if has_perm(role, "crm_sales_opp", "enable"):
        cq = (await db.execute(select(CRMQuote).where(
            func.upper(func.trim(CRMQuote.quote_number)) == num.upper()))).scalars().first()
        if cq is not None:
            its = (await db.execute(select(CRMQuoteItem).where(CRMQuoteItem.quote_id == cq.id)
                                    .order_by(CRMQuoteItem.line_number))).scalars().all()
            lines = [{"name": it.device_type or "", "detail": _spec(it.device_category, it.cpu, it.cpu_gen, it.ram, it.storage, it.grade, it.specs_note),
                      "qty": it.quantity or 0, "price": _amt(it.unit_price), "total": _amt(it.total_price)} for it in its]
            return _doc("quote", "Quotation", "Procurement Quotation", cq.quote_number,
                        [("Customer", await _contact(cq.contact_id)), ("Date", _d(cq.quote_date)),
                         ("Valid Until", _d(cq.valid_until)), ("Status", (cq.status or "").title()),
                         ("Payment", (cq.payment_status or "").title()), ("Total", _amt(cq.total_amount)),
                         ("Created By", cq.created_by or "")],
                        [["Quotation PDF", f"/crm/quotes/{cq.id}/print"], ["Open Quotation", f"/crm/quotes/{cq.id}"]], lines)
        so = (await db.execute(select(CRMSalesOrder).where(
            func.upper(func.trim(CRMSalesOrder.so_number)) == num.upper()))).scalars().first()
        if so is not None:
            show_price = has_perm(role, "crm_sales_opp", "pricing") or has_perm(role, "crm_sales_opp", "edit")
            its = (await db.execute(select(CRMSalesOrderItem).where(CRMSalesOrderItem.so_id == so.id)
                                    .order_by(CRMSalesOrderItem.line_number))).scalars().all()
            lines = [{"name": it.device_type or "", "detail": _spec(it.grade, it.specs_note), "qty": it.quantity or 0,
                      "price": _amt(it.unit_price) if show_price else "—",
                      "total": _amt(it.total_price) if show_price else "—"} for it in its]
            return _doc("so", "Sales Order", "Sales Order", so.so_number,
                        [("Customer", await _contact(so.contact_id)), ("Date", _d(so.so_date)),
                         ("Delivery", _d(so.expected_delivery_date)), ("Status", (so.status or "").title()),
                         ("Verified", "Yes" if so.verified else "No"),
                         ("Total", _amt(so.total_amount) if show_price else ""), ("Created By", so.created_by or "")],
                        [["Sales Order PDF", f"/crm/sales-orders/{so.id}/print"], ["Open Sales Order", f"/crm/sales-orders/{so.id}"]], lines)

    # Purchase Order
    if has_perm(role, "crm_purchase_orders", "enable"):
        po = (await db.execute(select(CRMPurchaseOrder).where(
            func.upper(func.trim(CRMPurchaseOrder.po_number)) == num.upper()))).scalars().first()
        if po is not None:
            its = (await db.execute(select(CRMPOLineItem).where(CRMPOLineItem.po_id == po.id)
                                    .order_by(CRMPOLineItem.sort_order))).scalars().all()
            lines = [{"name": it.item_name or it.device_type or "", "detail": _spec(it.description, it.lot_number, it.grade),
                      "qty": it.quantity or 0, "price": _amt(it.unit_price), "total": _amt(it.total_price)} for it in its]
            return _doc("po", "Purchase Order", "Purchase Order", po.po_number,
                        [("Supplier", await _contact(po.contact_id)), ("Date", _d(po.po_date)),
                         ("Delivery", _d(po.expected_delivery_date)), ("Status", (po.status or "").title()),
                         ("Payment", (po.payment_status or "").title()), ("Total", _amt(po.total_amount)),
                         ("Created By", po.created_by or "")],
                        [["Purchase Order PDF", f"/crm/purchase-orders/{po.id}/print"],
                         ["Open Purchase Order", f"/crm/purchase-orders/{po.id}"]], lines)
    return JSONResponse({"found": False})


async def _invoice_group(db, sale_id) -> list:
    """[{sale, device}] for every sale on the same Invoice Number (and the
    same billing company) as this sale, by Sale No. — just this sale when it
    has no Invoice Number (2026-12-01)."""
    import uuid as _uuid
    try:
        sid = _uuid.UUID(str(sale_id))
    except (ValueError, TypeError):
        return []
    row = (await db.execute(select(Sale, Device).join(Device, Sale.device_id == Device.id)
                            .where(Sale.id == sid))).first()
    if not row:
        return []
    sale = row[0]
    inv = (sale.invoice_no or "").strip()
    if not inv:
        return [{"sale": row[0], "device": row[1]}]
    q = (select(Sale, Device).join(Device, Sale.device_id == Device.id)
         .where(Sale.invoice_no == sale.invoice_no))
    if sale.company_id:
        q = q.where(Sale.company_id == sale.company_id)
    rows = (await db.execute(q.order_by(Sale.sale_number))).all()
    return [{"sale": s, "device": d} for s, d in rows] or [{"sale": row[0], "device": row[1]}]


async def _brand(db, company_id) -> dict:
    """Logo + Payment Terms from Company Setting (2026-12-01)."""
    from services.company_branding import branding
    try:
        return await branding(db, company_id, inline=True)
    except Exception:
        return {"logo_url": "", "payment_terms": ""}


@router.get("/waybill/{sale_id}", response_class=HTMLResponse)
async def print_waybill(
    request: Request,
    sale_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    group = await _invoice_group(db, sale_id)
    if not group:
        return RedirectResponse(url="/sales?error=Sale+not+found", status_code=302)
    sale, device = group[0]["sale"], group[0]["device"]
    for g in group:
        if str(g["sale"].id) == str(sale_id):
            sale, device = g["sale"], g["device"]
    company    = await _sale_company(db, sale)
    invoice_no = getattr(sale, "invoice_no", None) or sale.sale_number
    adp_qty = sum(int(g["sale"].adapter_qty or 0) for g in group)
    return templates.TemplateResponse("invoices/waybill.html", {
        "request": request, "current_user": current_user,
        "sale": sale, "device": device, "lot": None, "items": group, "adapter_qty": adp_qty,
        "company": company, "invoice_no": invoice_no,
        "brand": await _brand(db, company.get("id") or sale.company_id),
        "policy": await __import__("routers.terms_conditions", fromlist=["x"]).doc_policy(db, "sale_challan"),
    })
