"""CRM Quotes router — quote builder with line items and print view."""
from utils.price_export import price_export_block as _price_block   # Pricing Export (2026-11-03)
import os
from datetime import datetime, date, timedelta
from utils.timezone import app_now
from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import (
    FileResponse, HTMLResponse, RedirectResponse, StreamingResponse, Response,
)
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from templates_config import templates
from config import UPLOADS_DIR
from database import get_db
from auth.dependencies import get_current_user, verify_csrf
from services.po_pdf import build_po_pdf
from models.user import User, UserRole
from models.crm import (
    CRMContact, CRMQuote, CRMQuoteItem, CRMSalesOpportunity,
    MATERIAL_TYPES, GRADES,
)

router = APIRouter(prefix="/crm/quotes", tags=["crm-quotes"], dependencies=[Depends(verify_csrf)])


async def link_quote_to_deal(db, quote, kind: str, deal) -> None:
    """Link a quote to a Buyer Deal ("buyer") or Sourcing Deal ("supplier").
    A deal still before the Quote stage moves to Quote (2026-11-01). A new quote
    needs its own approval, so earlier quote approvals are asked again (2026-12-25)."""
    if deal.stage not in ("won", "lost", "payment", "received", "closed"):
        from services.deal_checks import reset_quote_approvals
        await reset_quote_approvals(db, "customer" if kind == "buyer" else "supplier", deal)
    if kind == "buyer":
        quote.opportunity_id = deal.id
        quote.sourcing_deal_id = None
        deal.quote_id = quote.id          # latest quote = the one an SO is made from
        if deal.stage in ("lead", "contacted", "screening"):
            deal.stage = "quote"
    else:
        quote.sourcing_deal_id = deal.id
        quote.opportunity_id = None
        if deal.stage in ("lead", "contacted", "inspection"):
            deal.stage = "quote"


async def _next_quote_number(db: AsyncSession) -> str:
    """QT-DEAL-<MMYYYY><NNNN> (2026-11-10, utils/quote_numbers.py)."""
    from utils.quote_numbers import next_quote_number
    return await next_quote_number(db, CRMQuote.quote_number, "DEAL", app_now().date())


# ── LIST ─────────────────────────────────────────────────────────────────────

@router.get("", response_class=HTMLResponse)
async def list_quotes(
    request: Request,
    q: str = Query(default=""),
    status: str = Query(default=""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    query = select(CRMQuote)
    if status:
        query = query.where(CRMQuote.status == status)
    result = await db.execute(query.order_by(CRMQuote.created_at.desc()))
    quotes = result.scalars().all()

    contact_ids = list({qt.contact_id for qt in quotes if qt.contact_id})
    contacts_map = {}
    if contact_ids:
        cr = await db.execute(select(CRMContact).where(CRMContact.id.in_(contact_ids)))
        for c in cr.scalars().all():
            contacts_map[str(c.id)] = c

    # build opps_map keyed by quote.id (CRMSalesOpportunity.quote_id → opportunity)
    quote_ids = [qt.id for qt in quotes]
    opps_map = {}
    if quote_ids:
        or_result = await db.execute(
            select(CRMSalesOpportunity).where(CRMSalesOpportunity.quote_id.in_(quote_ids))
        )
        for opp in or_result.scalars().all():
            opps_map[str(opp.quote_id)] = opp
    _oids = list({qt.opportunity_id for qt in quotes if qt.opportunity_id})
    if _oids:
        for opp in (await db.execute(select(CRMSalesOpportunity).where(
                CRMSalesOpportunity.id.in_(_oids)))).scalars().all():
            for qt in quotes:
                if qt.opportunity_id == opp.id:
                    opps_map[str(qt.id)] = opp

    if q:
        quotes = [qt for qt in quotes
                  if q.lower() in qt.quote_number.lower()
                  or (qt.contact_id and contacts_map.get(str(qt.contact_id)) and
                      q.lower() in contacts_map[str(qt.contact_id)].company_name.lower())]

    from services.doc_downloads import quote_downloads   # Download column (2026-11-10)
    downloads = await quote_downloads(db, quotes)
    return templates.TemplateResponse("crm/quotes/list.html", {
        "request": request, "current_user": current_user, "downloads": downloads,
        "quotes": quotes, "contacts_map": contacts_map, "opps_map": opps_map,
        "q": q, "status": status,
        "today": date.today(), "now": app_now(),
    })


# ── NEW ───────────────────────────────────────────────────────────────────────

@router.get("/new", response_class=HTMLResponse)
async def new_quote_form(
    request: Request,
    contact_id: str = Query(default=""),
    opp_id: str = Query(default=""),
    sourcing_deal_id: str = Query(default=""),
    # "Quote for Direct Deal" — the operator is writing the lines themselves,
    # so suppress lot autofill even when the deal has a lot behind it.
    direct: str = Query(default=""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from utils.price_export import price_add_block   # a quote is its prices (2026-11-03)
    _blk = price_add_block(current_user, "crm_quotes", "/crm/quotes")
    if _blk is not None:
        return _blk
    # 2026-11-16 (Pankaj): no separate page any more — the Create Quotation
    # modal on the Quotes list (same modal as Telecaller Quotations) opens with
    # these values; a deal's lot still prefills its lines.
    from urllib.parse import urlencode
    _q = {"new": "1", "type": "supplier" if (sourcing_deal_id or "").strip() else "buyer"}
    for _k, _v in (("contact_id", contact_id), ("opp_id", "" if (direct or "").strip() not in ("", "0", "false") else opp_id),
                   ("sourcing_deal_id", sourcing_deal_id)):
        if (_v or "").strip():
            _q[_k] = _v.strip()
    if (direct or "").strip() not in ("", "0", "false") and (opp_id or "").strip():
        _q["link_opp"] = opp_id.strip()
    return RedirectResponse(url="/crm/quotes?" + urlencode(_q), status_code=302)
    # All accounts (any type) — the form filters them by Contact Type (2026-11-01).
    contacts_r = await db.execute(
        select(CRMContact)
        .where(CRMContact.is_trashed.isnot(True),
               func.coalesce(CRMContact.status, "") != "blacklisted")
        .order_by(CRMContact.company_name)
    )
    contacts = contacts_r.scalars().all()

    # Supplier quote from a Sourcing Deal (2026-11-01): list suppliers and
    # preselect the deal's supplier (shown even if the account is inactive).
    sd_id = None
    if sourcing_deal_id and sourcing_deal_id.strip():
        from models.crm import CRMSourcingDeal
        try:
            sd = (await db.execute(select(CRMSourcingDeal).where(CRMSourcingDeal.id == sourcing_deal_id))).scalar_one_or_none()
        except Exception:
            sd = None
        if sd:
            sd_id = str(sd.id)
            if sd.contact_id and all(c.id != sd.contact_id for c in contacts):
                dc = (await db.execute(select(CRMContact).where(CRMContact.id == sd.contact_id))).scalar_one_or_none()
                if dc:
                    contacts = [dc] + list(contacts)
            if sd.contact_id and not contact_id:
                contact_id = str(sd.contact_id)

    # ── Prefill from the Buyer Deal's lot ────────────────────────────────────
    # Opened via "Create Quote" on a Buyer Deal. The opportunity has no lot FK —
    # it was created by Marking Won a partner bid, so the bid is what carries
    # the lot. Fill the buyer and one line per model in that lot.
    prefill_items, preselect, source_lot = [], contact_id, None
    is_direct = direct.strip() not in ("", "0", "false")
    # A direct-deal quote behaves like one written from scratch: one blank row,
    # no lot, no "nothing was auto-filled" notice.
    from_opp = bool(opp_id and opp_id.strip()) and not is_direct
    if opp_id and opp_id.strip():
        opp = (await db.execute(
            select(CRMSalesOpportunity).where(CRMSalesOpportunity.id == opp_id)
        )).scalar_one_or_none()
        if opp:
            if not preselect and opp.contact_id:
                preselect = str(opp.contact_id)
            if not is_direct:
                from services.opportunity_lot import lot_for_opportunity
                source_lot = await lot_for_opportunity(db, opp.id)
                if source_lot:
                    prefill_items = await _lot_prefill_for_opp(db, opp)

    today = date.today()
    valid_until = today + timedelta(days=15)
    return templates.TemplateResponse("crm/quotes/form.html", {
        "request": request, "current_user": current_user,
        "quote": None, "contacts": contacts,
        "preselect": preselect, "opp_id": opp_id, "sourcing_deal_id": sd_id,
        # from_opp + source_lot let the form say WHERE its lines came from, and
        # render no rows at all when a deal has no lot — a lone blank row there
        # is what browser autofill latches onto and fills with unrelated data.
        "prefill_items": prefill_items, "from_opp": from_opp,
        "source_lot": source_lot,
        "material_types": MATERIAL_TYPES, "grades": GRADES,
        "today": today.isoformat(), "valid_until": valid_until.isoformat(),
    })


async def _lot_prefill_for_opp(db: AsyncSession, opp) -> list[dict]:
    """One quote line per distinct model+grade in the lot this deal came from.

    Returns [] when the opportunity was created by hand rather than from a won
    bid — there is no lot to read in that case, and the form falls back to a
    single blank row.
    """
    from services.opportunity_lot import (
        lot_for_opportunity, winning_bid_for_opportunity,
    )

    lot = await lot_for_opportunity(db, opp.id)
    if not lot:
        return []
    # Price at the bid that won this deal, not the lot's internal target.
    bid = await winning_bid_for_opportunity(db, opp.id)
    return await lot_quote_lines(
        db, lot, amount=float(bid.bid_amount) if bid and bid.bid_amount else None)


async def quote_summary_rows(db: AsyncSession, quotes: list) -> list[dict]:
    """Summarise quotes for the "Quotes Generated" table.

    Shared by the Account and Buyer Deal pages so both show the same columns
    computed the same way.
    """
    if not quotes:
        return []
    qids = [q.id for q in quotes]
    opp_by_quote = {
        str(o.quote_id): o for o in (await db.execute(
            select(CRMSalesOpportunity).where(CRMSalesOpportunity.quote_id.in_(qids))
        )).scalars().all()
    }
    # Quotes carrying their own Buyer Deal link (multi-quote deals, 2026-11-01)
    _oids = list({q.opportunity_id for q in quotes if getattr(q, "opportunity_id", None)})
    if _oids:
        _om = {o.id: o for o in (await db.execute(
            select(CRMSalesOpportunity).where(CRMSalesOpportunity.id.in_(_oids)))).scalars().all()}
        for q in quotes:
            if q.opportunity_id in _om:
                opp_by_quote[str(q.id)] = _om[q.opportunity_id]
    items_by_quote: dict = {}
    for it in (await db.execute(
        select(CRMQuoteItem).where(CRMQuoteItem.quote_id.in_(qids))
    )).scalars().all():
        items_by_quote.setdefault(str(it.quote_id), []).append(it)

    rows = []
    for q in quotes:
        its = items_by_quote.get(str(q.id), [])
        opp = opp_by_quote.get(str(q.id))
        rows.append({
            "quote": q,
            "opp_number": opp.opp_number if opp else None,
            "opp_id": str(opp.id) if opp else None,
            "total_models": len(its),
            "total_qty": sum(int(i.quantity or 0) for i in its),
            "total_price": float(q.total_amount or 0),
            "has_pdf": quote_pdf_exists(q.id),
        })
    return rows


async def active_terms_by_type(db: AsyncSession) -> dict:
    """Active Terms & Conditions bucketed by type, for the Generate modal."""
    from models.terms import TermsCondition

    out = {"payment": [], "delivery": [], "disclaimer": []}
    for t in (await db.execute(
        select(TermsCondition).where(TermsCondition.is_active == True)  # noqa: E712
        .order_by(TermsCondition.display_order, TermsCondition.created_at)
    )).scalars().all():
        out.setdefault(t.term_type, []).append(t)
    return out


async def lot_quote_lines(db: AsyncSession, lot, amount=None) -> list[dict]:
    """The model summary of a lot, shaped as quote line items.

    Single source for both the Create Quote form's prefill and the one-click
    "Quote for Bid Won" path, so the two can never disagree about what a lot
    contains or what it should be priced at.

    `amount` is the total the lines must add up to. For a bid-won quote that is
    the winning bid — the price the dealer actually agreed to. It falls back to
    the lot's Target Selling Price only when no bid amount is known, since a
    target is an internal aspiration, not an agreed figure.
    """
    from models.device import Device
    from utils.master_data import master_options

    rows = (await db.execute(
        select(Device.model, Device.grade, Device.sub_category,
               func.count(Device.id).label("qty"))
        .where(Device.lot_id == lot.id, Device.is_active == True, Device.is_trashed == False)  # noqa: E712
        .group_by(Device.model, Device.grade, Device.sub_category)
        .order_by(func.count(Device.id).desc())
    )).all()
    # Devices with no model recorded would otherwise each become their own
    # nameless line — a junk row on a customer-facing quote. Drop them BEFORE
    # pricing, so the divisor below counts only what is actually being quoted.
    rows = [r for r in rows if (r.model or "").strip()]
    if not rows:
        return []

    # Per-unit price spreads the agreed total over the units being quoted —
    # deliberately NOT device_price, which is a buying cost and would quote the
    # customer at cost if the operator didn't notice. Dividing by the quoted
    # quantity (not the whole lot) is what makes the line totals add back up to
    # that total; counting unquotable stock would silently under-price.
    total = amount if amount else (
        float(lot.selling_price) if lot.selling_price else None)
    quoted_qty = sum(r.qty for r in rows)
    unit = round(float(total) / quoted_qty, 2) if total and quoted_qty else None

    # po_category is a Master Data list; only preselect when the device's
    # sub_category is actually one of its options, else leave it for the user.
    try:
        categories = set(master_options("po_category") or [])
    except Exception:
        categories = set()

    return [{
        "model": r.model,
        "grade": getattr(r.grade, "value", r.grade) or "",
        "po_category": r.sub_category if r.sub_category in categories else "",
        "quantity": r.qty,
        "unit_price": unit if unit else "",
    } for r in rows]


async def _line_fields(request, device_type, grade, po_category, quantity, unit_price):
    """The quote form posts its line items as device_type[] / grade[] / … (the
    browser keeps the brackets), which the plain Form() params never saw — so
    quotes saved with no line items (fixed 2026-11-11). Accept either spelling."""
    form = await request.form()
    def g(name, given):
        return form.getlist(name + "[]") or list(given or [])
    return (g("device_type", device_type), g("grade", grade), g("po_category", po_category),
            g("quantity", quantity), g("unit_price", unit_price))


@router.post("/new")
async def create_quote(
    request: Request,
    contact_id:         str = Form(default=None),
    opp_id:             str = Form(default=None),
    sourcing_deal_id:   str = Form(default=None),
    quote_kind:         str = Form(default="buyer"),   # buyer / supplier (Contact Type)
    create_deal:        str = Form(default=""),        # "now" / "later" (asked on the Quotes page)
    quote_date:         str = Form(default=None),
    valid_until:        str = Form(default=None),
    expected_close_date: str = Form(default=None),   # the modal's Expected Close Date = valid_until (2026-12-08)
    payment_terms:      str = Form(default=None),
    special_conditions: str = Form(default=None),
    ship_to_different:  str = Form(default=""),        # Ship To (2026-12-10)
    ship_address:       str = Form(default=""),
    ship_city:          str = Form(default=""),
    ship_state:         str = Form(default=""),
    notes: str = Form(default=None),
    from_entity:        str = Form(default=""),
    # line items sent as repeating fields
    device_type:        list = Form(default=[]),
    grade:              list = Form(default=[]),
    po_category:        list = Form(default=[]),
    quantity:           list = Form(default=[]),
    unit_price:         list = Form(default=[]),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    def _d(v):
        if v and v.strip():
            try: return datetime.strptime(v.strip(), "%Y-%m-%d").date()
            except: return None
        return None

    device_type, grade, po_category, quantity, unit_price = await _line_fields(
        request, device_type, grade, po_category, quantity, unit_price)
    quote_number = await _next_quote_number(db)
    from utils.master_data import clean_from_entity
    if not (from_entity or "").strip():   # Company Detail dropdown (2026-11-16): its entity
        _cid = ((await request.form()).get("company_id") or "").strip()
        if _cid:
            from models.company import Company as _Co
            try:
                _co = await db.get(_Co, __import__("uuid").UUID(_cid))
                from_entity = (_co.company_entity or "") if _co else ""
            except ValueError:
                pass
    quote = CRMQuote(
        quote_number=quote_number,
        from_entity=await clean_from_entity(db, from_entity),
        contact_id=contact_id or None,
        quote_date=_d(quote_date) or date.today(),
        valid_until=_d(valid_until or expected_close_date),
        payment_terms=payment_terms or None,
        special_conditions=special_conditions or None,
        notes=(notes or "").strip() or None,
        **__import__("services.ship_to", fromlist=["x"]).ship_fields(ship_to_different, ship_address, ship_city, ship_state),
        status="added",
        created_by=current_user.username,
    )
    if sourcing_deal_id and sourcing_deal_id.strip():
        try:
            from uuid import UUID as _U
            quote.sourcing_deal_id = _U(sourcing_deal_id.strip())
        except ValueError:
            pass
    db.add(quote)
    await db.flush()  # get quote.id
    from services.audit_engine import audit
    await audit(db, action="CRM_QUOTE_CREATED", user=current_user, table_name="crm_quotes",
                record_id=str(quote.id), new_value={"quote_number": quote.quote_number}, request=request)

    grand_total = 0.0
    # Create Quotation modal (2026-11-16, Pankaj): the full line (Device
    # Category, Make, Model Name, CPU, CPU Gen, RAM, Storage, Grade, Qty, Unit /
    # Total Price), same as Telecaller quotations — services/quote_lines.py.
    from services.quote_lines import read_lines, title_of, spec_note
    _form = await request.form()
    _new = read_lines(_form) if (_form.getlist("device_category") or _form.getlist("device_category[]")) else []
    # Line Item Master lines (2026-12-09, Pankaj): Product / Service / Solution Name picked
    # per line; the name, its category and (products) the Product Master specs are copied
    # onto the line, so later edits in the master change no quote.
    _kind = (_form.get("item_kind") or "").strip()
    _li_ids = _form.getlist("line_item_id") or _form.getlist("line_item_id[]")
    if _kind in ("product", "service", "solution") and _li_ids:
        from services.quote_lines import money as _money
        from models.line_item_master import LineItemMaster
        from models.product_master import PMProduct
        import uuid as _uuid
        _qs, _us, _ts = (_form.getlist("quantity"), _form.getlist("unit_price"), _form.getlist("total_price"))
        # Products: CPU / CPU Gen / RAM / Storage picked on the line (2026-12-11) — used
        # where the Product Name has no Product Master specs (e.g. a name from Reload).
        _ks = {f: _form.getlist("k_" + f) for f in ("cpu", "cpu_gen", "ram", "storage")}
        _new, _kind_rows = [], []
        for i, raw in enumerate(_li_ids):
            try:
                li = await db.get(LineItemMaster, _uuid.UUID((raw or "").strip()))
            except ValueError:
                li = None
            if li is None or li.item_kind != _kind or li.is_active is False:
                continue
            try:
                qty = max(1, int(float((_qs[i] if i < len(_qs) else "") or 1)))
            except ValueError:
                qty = 1
            u_raw = _us[i] if i < len(_us) else ""
            if (u_raw or "").strip():
                u = _money(u_raw); t = _money(u * qty)
            else:
                t = _money(_ts[i] if i < len(_ts) else 0); u = _money(t / qty)
            spec, pm = {}, None
            if _kind == "product" and li.pm_product_id:
                pm = await db.get(PMProduct, li.pm_product_id)
                if pm:
                    spec = {"make": pm.make, "cpu": pm.cpu, "cpu_gen": pm.cpu_gen, "ram": pm.ram_size, "storage": pm.storage_size}
            if _kind == "product":
                for f, vals in _ks.items():
                    v = ((vals[i] if i < len(vals) else "") or "").strip()[:50]
                    if v and not spec.get(f):
                        spec[f] = v
                if not spec.get("make") and " / " in (li.name or ""):
                    spec["make"] = li.name.split(" / ")[0].strip()[:100]
            _kind_rows.append((li, qty, u, t, spec, pm))
        for i, (li, qty, u, t, spec, pm) in enumerate(_kind_rows):
            grand_total += float(t)
            # device_type is 100 characters: a product line reads "<make> <model>" with
            # its specs under it (as before); a longer service / solution name is kept whole
            # in the note under the line.
            if _kind == "product" and spec:
                _mdl = pm.model if pm else (li.name.split(" / ")[1].strip() if len((li.name or "").split(" / ")) > 1 else li.name)
                title = " ".join(x for x in (spec.get("make"), _mdl) if x)[:100] or li.name.replace(" / ", " ")[:100]
                note = " · ".join(x for x in (spec.get("cpu"), spec.get("cpu_gen"),
                                              (spec.get("ram") + " RAM") if spec.get("ram") else None, spec.get("storage")) if x)
            else:
                # a Product Name from Reload is "<Make> / <Model>" -> "<Make> <Model>" (2026-12-11)
                title = (li.name.replace(" / ", " ") if _kind == "product" else li.name)[:100]
                note = li.name if len(li.name) > 100 else (li.description or "")
            db.add(CRMQuoteItem(
                quote_id=quote.id, line_number=i + 1, device_type=title, item_kind=_kind, line_item_id=li.id,
                item_category=li.category, po_category=li.category,
                device_category=(li.category if _kind == "product" else None),
                make=(spec.get("make") or None), cpu=(spec.get("cpu") or None), cpu_gen=(spec.get("cpu_gen") or None),
                ram=(spec.get("ram") or None), storage=(spec.get("storage") or None),
                specs_note=(note or None), quantity=qty, unit_price=u, total_price=t, sort_order=i))
        device_type = []
    for i, ln in enumerate(_new):
        grand_total += float(ln["total_price"])
        db.add(CRMQuoteItem(
            quote_id=quote.id, line_number=i + 1, device_type=title_of(ln), grade=(ln["grade"] or None),
            po_category=ln["device_category"], device_category=ln["device_category"], make=ln["make"],
            cpu=ln["cpu"], cpu_gen=ln["cpu_gen"], ram=ln["ram"], storage=ln["storage"],
            specs_note=spec_note(ln) or None, quantity=ln["quantity"], unit_price=ln["unit_price"],
            total_price=ln["total_price"], sort_order=i))
    if _new:
        device_type = []
    for i, dt in enumerate(device_type):
        if not dt or not dt.strip():
            continue
        qty  = int(quantity[i]) if i < len(quantity) and quantity[i].strip() else 1
        uprc = float(unit_price[i]) if i < len(unit_price) and unit_price[i].strip() else 0
        tot  = round(qty * uprc, 2)
        grand_total += tot
        item = CRMQuoteItem(
            quote_id=quote.id,
            line_number=i + 1,
            # Column header is "Model Name" on the form — the column keeps its
            # original name so existing quotes and the print view still read.
            device_type=dt.strip(),
            grade=grade[i] if i < len(grade) else None,
            po_category=(po_category[i].strip() or None) if i < len(po_category) and po_category[i] else None,
            quantity=qty,
            unit_price=uprc,
            total_price=tot,
            sort_order=i,
        )
        db.add(item)

    quote.total_amount = round(grand_total, 2)

    # link to opportunity if provided
    if opp_id and opp_id.strip():
        opp_r = await db.execute(select(CRMSalesOpportunity).where(CRMSalesOpportunity.id == opp_id))
        opp = opp_r.scalar_one_or_none()
        if opp:
            await link_quote_to_deal(db, quote, "buyer", opp)

    # "Create Deal Now" from the Quotes page (2026-11-01): new deal at Quote stage
    if (create_deal or "").strip() == "now" and not quote.opportunity_id and not quote.sourcing_deal_id:
        contact = (await db.execute(select(CRMContact).where(CRMContact.id == quote.contact_id))).scalar_one_or_none() if quote.contact_id else None
        title = f"{contact.company_name if contact else 'Deal'} — {quote_number}"
        from services.deal_checks import oem_of_quote   # Closing date + OEM on every deal (2026-12-25)
        await db.flush()
        if not quote.valid_until:
            quote.valid_until = date.today() + timedelta(days=15)
        if (quote_kind or "buyer") == "supplier":
            from models.crm import CRMSourcingDeal
            from routers.crm_sourcing import _next_deal_number
            deal = CRMSourcingDeal(deal_number=await _next_deal_number(db), contact_id=quote.contact_id,
                                   from_entity=quote.from_entity,
                                   title=title, stage="quote", created_by=current_user.username,
                                   expected_close_date=quote.valid_until, oem=await oem_of_quote(db, quote),
                                   assigned_to=current_user.username)
            db.add(deal); await db.flush()
            await link_quote_to_deal(db, quote, "supplier", deal)
            await save_quote_pdf(db, quote)
            await db.commit()
            return RedirectResponse(url=f"/crm/sourcing/{deal.id}?success=Sourcing+Deal+{deal.deal_number}+created+with+quote+{quote_number}", status_code=302)
        from routers.crm_sales import _next_opp_number
        opp = CRMSalesOpportunity(opp_number=await _next_opp_number(db), contact_id=quote.contact_id,
                                  from_entity=quote.from_entity,
                                  title=title, stage="quote", created_by=current_user.username,
                                  expected_close_date=quote.valid_until, oem=await oem_of_quote(db, quote),
                                  assigned_to=current_user.username)
        db.add(opp); await db.flush()
        await link_quote_to_deal(db, quote, "buyer", opp)
        await save_quote_pdf(db, quote)
        await db.commit()
        return RedirectResponse(url=f"/crm/sales/{opp.id}?success=Buyer+Deal+{opp.opp_number}+created+with+quote+{quote_number}", status_code=302)

    await save_quote_pdf(db, quote)   # the downloadable quote (2026-11-11)
    await db.commit()
    if quote.sourcing_deal_id:
        return RedirectResponse(url=f"/crm/sourcing/{quote.sourcing_deal_id}?success=Quote+{quote_number}+created", status_code=302)
    return RedirectResponse(url=f"/crm/quotes/{quote.id}?success=Quote+created", status_code=302)


# ── QUOTE FOR BID WON (one click, straight from the lot) ─────────────────────

@router.post("/from-lot")
async def create_quote_from_lot(
    request: Request,
    lot_id: str = Form(...),
    contact_id: str = Form(default=""),
    opp_id: str = Form(default=""),
    return_to: str = Form(default=""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Build a quote from a won lot without going through the form.

    Same line-item derivation the Create Quote page uses, so a bid-won quote and
    a hand-built one from the same lot come out identical.
    """
    from models.lot import Lot

    lot = (await db.execute(select(Lot).where(Lot.id == lot_id))).scalar_one_or_none()
    if not lot:
        return RedirectResponse(url=f"{return_to or '/crm/quotes'}?error=Lot+not+found",
                                status_code=302)

    # Price at the winning bid for this lot — the figure the dealer agreed to.
    from services.opportunity_lot import won_bid_for_lot
    bid = await won_bid_for_lot(db, lot.id, contact_id or None)
    lines = await lot_quote_lines(
        db, lot, amount=float(bid.bid_amount) if bid and bid.bid_amount else None)
    if not lines:
        return RedirectResponse(
            url=f"{return_to or '/crm/quotes'}?error=Lot+{lot.lot_number}+has+no+stock+to+quote",
            status_code=302)

    # An opportunity supplies the buyer when the caller did not name one.
    opp = None
    if opp_id.strip():
        opp = (await db.execute(select(CRMSalesOpportunity)
                                .where(CRMSalesOpportunity.id == opp_id))).scalar_one_or_none()
    if not contact_id.strip() and opp and opp.contact_id:
        contact_id = str(opp.contact_id)

    quote = CRMQuote(
        quote_number=await _next_quote_number(db),
        from_entity=getattr(current_user, "entity", None),   # From Entity: the creator's (2026-11-10)
        contact_id=contact_id or None,
        quote_date=date.today(),
        valid_until=date.today() + timedelta(days=15),
        status="added",
        created_by=current_user.username,
    )
    db.add(quote)
    await db.flush()
    from services.audit_engine import audit
    await audit(db, action="CRM_QUOTE_CREATED", user=current_user, table_name="crm_quotes",
                record_id=str(quote.id), new_value={"quote_number": quote.quote_number, "from": "lot"},
                request=request)

    grand_total = 0.0
    for i, ln in enumerate(lines):
        qty  = int(ln["quantity"] or 1)
        uprc = float(ln["unit_price"] or 0)
        tot  = round(qty * uprc, 2)
        grand_total += tot
        db.add(CRMQuoteItem(
            quote_id=quote.id, line_number=i + 1,
            device_type=ln["model"], grade=ln["grade"] or None,
            po_category=ln["po_category"] or None,
            quantity=qty, unit_price=uprc, total_price=tot, sort_order=i,
        ))
    quote.total_amount = round(grand_total, 2)

    if opp:
        await link_quote_to_deal(db, quote, "buyer", opp)

    await save_quote_pdf(db, quote)   # the downloadable quote (2026-11-11)
    await db.commit()
    dest = return_to or f"/crm/quotes/{quote.id}"
    sep = "&" if "?" in dest else "?"
    return RedirectResponse(
        url=f"{dest}{sep}success=Quote+{quote.quote_number}+created+from+Lot+{lot.lot_number}",
        status_code=302)


# ── DETAIL / PRINT PREVIEW ────────────────────────────────────────────────────

@router.get("/{quote_id}", response_class=HTMLResponse)
async def quote_detail(
    request: Request,
    quote_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(select(CRMQuote).where(CRMQuote.id == quote_id))
    quote = result.scalar_one_or_none()
    if not quote:
        return RedirectResponse(url="/crm/quotes?error=Quote+not+found", status_code=302)

    items_r = await db.execute(
        select(CRMQuoteItem).where(CRMQuoteItem.quote_id == quote.id)
        .order_by(CRMQuoteItem.sort_order)
    )
    items = items_r.scalars().all()

    contact = None
    if quote.contact_id:
        cr = await db.execute(select(CRMContact).where(CRMContact.id == quote.contact_id))
        contact = cr.scalar_one_or_none()

    opp = None
    if quote.opportunity_id:
        opp = (await db.execute(select(CRMSalesOpportunity).where(
            CRMSalesOpportunity.id == quote.opportunity_id))).scalar_one_or_none()
    if not opp:
        opp = (await db.execute(select(CRMSalesOpportunity).where(
            CRMSalesOpportunity.quote_id == quote.id))).scalars().first()

    # Supplier quote's Sourcing Deal, and — for an unlinked quote — the open
    # deals of the matching type for this account to Link to (2026-11-01).
    from models.crm import CRMSourcingDeal
    sdeal = None
    if quote.sourcing_deal_id:
        sdeal = (await db.execute(select(CRMSourcingDeal).where(
            CRMSourcingDeal.id == quote.sourcing_deal_id))).scalar_one_or_none()
    link_kind, link_deals = None, []
    if not opp and not sdeal:
        ctype = (contact.contact_type if contact else "") or "buyer"
        link_kind = "supplier" if ctype == "supplier" else "buyer"
        model = CRMSourcingDeal if link_kind == "supplier" else CRMSalesOpportunity
        dq = select(model).where(model.stage.notin_(("won", "lost", "closed")))
        if quote.contact_id:
            dq = dq.where(model.contact_id == quote.contact_id)
        link_deals = (await db.execute(dq.order_by(model.created_at.desc()))).scalars().all()

    material_map = dict(MATERIAL_TYPES)
    today = date.today()
    is_expired = (quote.valid_until and quote.valid_until < today and
                  quote.status not in ("approved", "rejected"))

    from services.record_history import record_history   # History card (2026-11-09)
    _history = await record_history(db, quote.id)
    return templates.TemplateResponse("crm/quotes/detail.html", {
        "history": _history,
        "request": request, "current_user": current_user,
        "quote": quote, "items": items, "contact": contact, "opp": opp,
        "material_map": material_map, "is_expired": is_expired, "today": today,
        "sdeal": sdeal, "link_kind": link_kind, "link_deals": link_deals,
    })


# ── EDIT (2026-11-11, Pankaj) ────────────────────────────────────────────────
# Edit Quote on the quote page opens the New Quote form prefilled with this
# quote. The quote keeps its number, deal link and status; its line items are
# replaced by the ones submitted. Approved / Rejected quotes are final.
QUOTE_LOCKED = ("approved", "rejected")


@router.get("/{quote_id}/edit", response_class=HTMLResponse)
async def edit_quote_form(
    request: Request,
    quote_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from sqlalchemy.orm import selectinload
    from utils.price_export import price_add_block
    _blk = price_add_block(current_user, "crm_quotes", f"/crm/quotes/{quote_id}")
    if _blk is not None:
        return _blk
    try:
        quote = (await db.execute(select(CRMQuote).options(selectinload(CRMQuote.items))
                                  .where(CRMQuote.id == quote_id))).scalar_one_or_none()
    except Exception:
        quote = None
    if not quote:
        return RedirectResponse(url="/crm/quotes?error=Quote+not+found", status_code=302)
    if (quote.status or "") in QUOTE_LOCKED:
        return RedirectResponse(url=f"/crm/quotes/{quote.id}?error=An+{quote.status}+quote+cannot+be+edited", status_code=302)
    contacts = (await db.execute(
        select(CRMContact).where(CRMContact.is_trashed.isnot(True),
                                 func.coalesce(CRMContact.status, "") != "blacklisted")
        .order_by(CRMContact.company_name))).scalars().all()
    if quote.contact_id and all(c.id != quote.contact_id for c in contacts):
        dc = (await db.execute(select(CRMContact).where(CRMContact.id == quote.contact_id))).scalar_one_or_none()
        if dc:
            contacts = [dc] + list(contacts)   # keep the quote's own account selectable
    today = date.today()
    return templates.TemplateResponse("crm/quotes/form.html", {
        "request": request, "current_user": current_user,
        "quote": quote, "contacts": contacts, "preselect": None,
        "opp_id": "", "sourcing_deal_id": None, "edit_kind": "supplier" if quote.sourcing_deal_id else "buyer",
        "prefill_items": [], "from_opp": False, "source_lot": None,
        "material_types": MATERIAL_TYPES, "grades": GRADES,
        "today": today.isoformat(), "valid_until": (today + timedelta(days=15)).isoformat(),
    })


@router.post("/{quote_id}/edit")
async def update_quote(
    request: Request,
    quote_id: str,
    contact_id:         str = Form(default=None),
    quote_date:         str = Form(default=None),
    valid_until:        str = Form(default=None),
    payment_terms:      str = Form(default=None),
    special_conditions: str = Form(default=None),
    ship_to_different:  str = Form(default=""),        # Ship To (2026-12-10)
    ship_address:       str = Form(default=""),
    ship_city:          str = Form(default=""),
    ship_state:         str = Form(default=""),
    notes: str = Form(default=None),
    from_entity:        str = Form(default=""),
    device_type:        list = Form(default=[]),
    grade:              list = Form(default=[]),
    po_category:        list = Form(default=[]),
    quantity:           list = Form(default=[]),
    unit_price:         list = Form(default=[]),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from utils.price_export import price_add_block
    _blk = price_add_block(current_user, "crm_quotes", f"/crm/quotes/{quote_id}")
    if _blk is not None:
        return _blk
    try:
        quote = (await db.execute(select(CRMQuote).where(CRMQuote.id == quote_id))).scalar_one_or_none()
    except Exception:
        quote = None
    if not quote:
        return RedirectResponse(url="/crm/quotes?error=Quote+not+found", status_code=302)
    if (quote.status or "") in QUOTE_LOCKED:
        return RedirectResponse(url=f"/crm/quotes/{quote.id}?error=An+{quote.status}+quote+cannot+be+edited", status_code=302)

    def _d(v):
        try:
            return datetime.strptime(v.strip(), "%Y-%m-%d").date() if v and v.strip() else None
        except ValueError:
            return None

    device_type, grade, po_category, quantity, unit_price = await _line_fields(
        request, device_type, grade, po_category, quantity, unit_price)
    lines = []
    for i, dt in enumerate(device_type):
        if not dt or not dt.strip():
            continue
        try:
            qty = int(quantity[i]) if i < len(quantity) and str(quantity[i]).strip() else 1
        except ValueError:
            qty = 1
        try:
            uprc = float(unit_price[i]) if i < len(unit_price) and str(unit_price[i]).strip() else 0.0
        except ValueError:
            uprc = 0.0
        lines.append((dt.strip(), grade[i] if i < len(grade) and grade[i] else None,
                      (po_category[i].strip() or None) if i < len(po_category) and po_category[i] else None,
                      max(qty, 1), max(uprc, 0.0)))
    if not lines:
        return RedirectResponse(url=f"/crm/quotes/{quote.id}/edit?error=Add+at+least+one+line+item", status_code=302)

    old_items = (await db.execute(select(CRMQuoteItem).where(CRMQuoteItem.quote_id == quote.id))).scalars().all()
    old = {"contact_id": str(quote.contact_id) if quote.contact_id else None, "from_entity": quote.from_entity,
           "quote_date": str(quote.quote_date) if quote.quote_date else None,
           "valid_until": str(quote.valid_until) if quote.valid_until else None,
           "payment_terms": quote.payment_terms, "special_conditions": quote.special_conditions,
           "total_amount": float(quote.total_amount or 0),
           "items": [{"model": it.device_type, "grade": it.grade, "po_category": it.po_category,
                      "qty": it.quantity, "unit_price": float(it.unit_price or 0)} for it in old_items]}

    from utils.master_data import clean_from_entity
    if contact_id and contact_id.strip():
        try:
            from uuid import UUID as _U
            quote.contact_id = _U(contact_id.strip())
        except ValueError:
            pass
    quote.from_entity = await clean_from_entity(db, from_entity)
    quote.quote_date = _d(quote_date) or quote.quote_date or date.today()
    quote.valid_until = _d(valid_until)
    quote.payment_terms = (payment_terms or "").strip() or None
    quote.special_conditions = (special_conditions or "").strip() or None
    # Ship To (2026-12-10): only when the form sent the choice (older forms keep what was saved)
    if (ship_to_different or "").strip() != "":
        from services.ship_to import ship_fields as _shipf
        for _k, _v in _shipf(ship_to_different, ship_address, ship_city, ship_state).items():
            setattr(quote, _k, _v)
    if notes is not None:
        quote.notes = notes.strip() or None

    # audit first (old items are in old_value), then replace the line items
    grand_total = round(sum(q * u for _m, _g, _c, q, u in lines), 2)
    from services.audit_engine import audit
    await audit(db, action="CRM_QUOTE_UPDATED", user=current_user, table_name="crm_quotes",
                record_id=str(quote.id), old_value=old,
                new_value={"quote_number": quote.quote_number, "total_amount": grand_total,
                           "items": [{"model": m, "grade": g, "po_category": c, "qty": q, "unit_price": u}
                                     for m, g, c, q, u in lines]},
                request=request)
    for it in old_items:
        await db.delete(it)
    await db.flush()
    for n, (m, g, c, q, u) in enumerate(lines):
        db.add(CRMQuoteItem(quote_id=quote.id, line_number=n + 1, device_type=m, grade=g, po_category=c,
                            quantity=q, unit_price=u, total_price=round(q * u, 2), sort_order=n))
    quote.total_amount = grand_total
    await save_quote_pdf(db, quote)   # edit refreshes the downloadable quote
    await db.commit()
    return RedirectResponse(url=f"/crm/quotes/{quote.id}?success=Quote+{quote.quote_number}+updated", status_code=302)


# ── PRINT VIEW (no sidebar — for printing) ───────────────────────────────────

@router.get("/{quote_id}/print", response_class=HTMLResponse)
async def quote_print(
    request: Request,
    quote_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # Pricing View (2026-11-03): this page is all amounts — not shown without it.
    from utils.price_export import price_view_block as _pvb
    _pvblk = _pvb(current_user, "crm_quotes", "/crm/quotes")
    if _pvblk is not None:
        return _pvblk
    _blk = _price_block(current_user, 'crm_quotes', f"/crm/quotes/{quote_id}")   # Pricing Export (2026-11-03)
    if _blk is not None:
        return _blk
    result = await db.execute(select(CRMQuote).where(CRMQuote.id == quote_id))
    quote = result.scalar_one_or_none()
    if not quote:
        return RedirectResponse(url="/crm/quotes", status_code=302)

    items_r = await db.execute(
        select(CRMQuoteItem).where(CRMQuoteItem.quote_id == quote.id)
        .order_by(CRMQuoteItem.sort_order)
    )
    items = items_r.scalars().all()

    contact = None
    if quote.contact_id:
        cr = await db.execute(select(CRMContact).where(CRMContact.id == quote.contact_id))
        contact = cr.scalar_one_or_none()

    from routers.settings import get_company_settings
    company = await get_company_settings(db, entity=await _quote_entity(db, quote))   # deal's From Entity (2026-11-11)
    # Tax Invoice layout (2026-12-10, Pankaj) — services/doc_generic.
    from services.doc_generic import build_doc, party_lines, ship_block
    _party = dict(heading="Bill To", name=(contact.company_name if contact else "") or "—",
                  lines=party_lines(attn=getattr(contact, "contact_person", None), gstin=getattr(contact, "gstin", None),
                                    address=getattr(contact, "address", None), city=getattr(contact, "city", None),
                                    state=getattr(contact, "state", None), pincode=getattr(contact, "pincode", None),
                                    phone=getattr(contact, "phone", None), email=getattr(contact, "email", None)))
    _ship = ship_block(quote, _party)   # Ship To (2026-12-10)
    # Product column (2026-12-11, Pankaj, same as the Telecaller quotation): "<Make>
    # <Model Name>" in bold, the hardware specs under it — no Make / Grade clutter.
    _lines = []
    for it in items:
        _kind = (getattr(it, "item_kind", None) or "product").lower()
        _model = (it.device_type or "").replace(" / ", " ").strip()
        _make = it.make or ""
        if _make and _model.lower().startswith(_make.lower()):
            _make = ""
        _title = " ".join(x for x in [_make, _model] if x) or "—"
        if _kind == "product":
            _small = " · ".join(x for x in [it.cpu, it.cpu_gen, it.ram, it.storage] if x) \
                or (it.specs_note or "") or (it.item_category or it.device_category or it.po_category or "")
        else:   # service / solution: its description (or full name) and category
            _small = " · ".join(x for x in [it.specs_note, it.item_category] if x)
        _lines.append(dict(name=_title, small=_small,
                           hsn="8471" if _kind == "product" else "", qty=it.quantity or 0, total=it.total_price or 0))
    ctx = await build_doc(
        db, title="QUOTATION", code=quote.quote_number, company=company,
        details=dict(heading="Quotation Details", number=quote.quote_number, rows=[
            ("Date", quote.quote_date.strftime("%d/%m/%Y") if quote.quote_date else ""),
            ("Valid Until", quote.valid_until.strftime("%d/%m/%Y") if quote.valid_until else ""),
            ("Status", (quote.status or "").replace("_", " ").title())]),
        bill_to=_party, ship_to=_ship, lines=_lines, party_state=getattr(contact, "state", None),
        period={"title": "Quotation Validity", "rows": [{"duration": "Valid", "start": quote.quote_date,
                                                         "end": quote.valid_until, "count": None}]},
        sections=[("Payment Terms", quote.payment_terms), ("Special Conditions", quote.special_conditions)],
        declare="This quotation is valid until the date shown. Prices include GST.",
        back_url=f"/crm/quotes/{quote.id}", back_label="Back to Quote", policy_key="crm_quote")
    return templates.TemplateResponse("docs/generic.html", dict(ctx, request=request, current_user=current_user))


# ── DOCUMENT GENERATION ───────────────────────────────────────────────────────

class _QuoteLine:
    """Adapter so quote items can feed the shared PO/Quote PDF layout, which
    reads .item_name / .description / .quantity / .total_price."""

    def __init__(self, item):
        self.item_name   = item.device_type or ""
        bits = [b for b in (item.grade, item.po_category, item.specs_note) if b]
        self.description = " · ".join(bits)
        self.quantity    = item.quantity
        self.unit_price  = item.unit_price
        self.total_price = item.total_price


async def _quote_entity(db: AsyncSession, quote):
    """The company on the document follows the deal's From Entity (2026-11-11),
    else the quote's own."""
    from models.crm import CRMSourcingDeal
    deal = None
    if quote.sourcing_deal_id:
        deal = (await db.execute(select(CRMSourcingDeal).where(CRMSourcingDeal.id == quote.sourcing_deal_id))).scalar_one_or_none()
    elif quote.opportunity_id:
        deal = (await db.execute(select(CRMSalesOpportunity).where(CRMSalesOpportunity.id == quote.opportunity_id))).scalar_one_or_none()
    return (getattr(deal, "from_entity", None) if deal else None) or quote.from_entity


QUOTE_DOC_SECTIONS = {"account": True, "company": True, "items": True,
                      "payment": True, "delivery": True, "conditions": True}


async def save_quote_pdf(db: AsyncSession, quote) -> bool:
    """Quote document, made automatically (2026-11-11, Pankaj) whenever a quote
    is added or edited — no Generate step: Company (deal's entity), Account,
    Line Items and the active Payment / Delivery / Disclaimer terms. Stored at
    quote_pdf_path(); every Download link serves it. Never raises: a failed
    render must not lose the quote itself."""
    try:
        await db.flush()
        pdf_bytes = await _render_quote_pdf(db, quote, sections=QUOTE_DOC_SECTIONS)
        path = quote_pdf_path(quote.id)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(pdf_bytes)
        return True
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Quote document for %s not written", getattr(quote, "quote_number", "?"))
        return False


async def _quote_pdf(db: AsyncSession, quote, *, sections, term_ids=None, company_id=None):
    """Build, store and return the quote PDF (Generate route, kept for old links)."""
    pdf_bytes = await _render_quote_pdf(db, quote, sections=sections, term_ids=term_ids, company_id=company_id)
    try:
        path = quote_pdf_path(quote.id)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(pdf_bytes)
    except OSError:
        pass
    return Response(
        content=pdf_bytes, media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{quote.quote_number}.pdf"'},
    )


async def _render_quote_pdf(db: AsyncSession, quote, *, sections, term_ids=None, company_id=None) -> bytes:
    """Build the quote PDF bytes. term_ids maps 'payment'/'delivery'/'disclaimer' to a
    single chosen TermsCondition id; absent or blank means include every active
    policy of that type."""
    import io
    from models.terms import TermsCondition
    from routers.settings import get_company_settings
    from routers.terms_conditions import get_active_terms

    items = (await db.execute(
        select(CRMQuoteItem).where(CRMQuoteItem.quote_id == quote.id)
        .order_by(CRMQuoteItem.sort_order)
    )).scalars().all()

    contact = None
    if quote.contact_id:
        contact = (await db.execute(
            select(CRMContact).where(CRMContact.id == quote.contact_id)
        )).scalar_one_or_none()

    async def _terms(kind, enabled):
        if not enabled:
            return []
        chosen = (term_ids or {}).get(kind)
        if chosen:
            row = (await db.execute(
                select(TermsCondition).where(TermsCondition.id == chosen)
            )).scalar_one_or_none()
            return [row] if row else []
        return await get_active_terms(db, kind)

    company = await get_company_settings(db, company_id, entity=await _quote_entity(db, quote))
    return build_po_pdf(
        po_number=quote.quote_number,
        po_date=quote.quote_date.strftime("%d %b %Y") if quote.quote_date else "",
        company=company, contact=contact,
        line_items=[_QuoteLine(i) for i in items],
        payment_terms=await _terms("payment",    sections.get("payment")),
        delivery_terms=await _terms("delivery",  sections.get("delivery")),
        disclaimers=await _terms("disclaimer",   sections.get("conditions")),
        sections=sections, total_amount=float(quote.total_amount or 0),
        doc_title="QUOTATION",
        account_label="Account Details (Supplier)" if quote.sourcing_deal_id else "Account Details (Buyer)",
    )


@router.post("/{quote_id}/generate")
async def generate_quote_doc(
    request: Request,
    quote_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Generate + download the quote document with the sections and the
    specific Terms & Conditions entries picked in the modal."""
    quote = (await db.execute(select(CRMQuote).where(CRMQuote.id == quote_id))).scalar_one_or_none()
    if not quote:
        return RedirectResponse(url="/crm/quotes?error=Quote+not+found", status_code=302)

    form = await request.form()
    term_ids = {
        "payment":    (form.get("payment_term_id")    or "").strip(),
        "delivery":   (form.get("delivery_term_id")   or "").strip(),
        "disclaimer": (form.get("disclaimer_term_id") or "").strip(),
    }
    sections = {
        "account":    bool(form.get("include_account")),
        "company":    bool(form.get("include_company")),
        "items":      bool(form.get("include_items")),
        # A terms block is included when the operator picked a policy for it.
        "payment":    bool(term_ids["payment"]),
        "delivery":   bool(term_ids["delivery"]),
        "conditions": bool(term_ids["disclaimer"]),
    }
    company_id = (form.get("company_id") or "").strip()
    from services.audit_engine import audit
    await audit(db, action="CRM_QUOTE_DOCUMENT_GENERATED", user=current_user, table_name="crm_quotes",
                record_id=str(quote.id), new_value={"quote_number": quote.quote_number}, request=request)
    await db.commit()
    return await _quote_pdf(db, quote, sections=sections, term_ids=term_ids, company_id=company_id)


def quote_pdf_path(quote_id) -> str:
    """Where a generated quote document is kept on disk.

    Keyed by the quote's id, not its number: quote numbers come from a count
    and are reused after a deletion, so a new quote would otherwise inherit the
    deleted one's document and offer it as its own.
    """
    return os.path.join(UPLOADS_DIR, "quotes", f"{quote_id}.pdf")


def quote_pdf_exists(quote_id) -> bool:
    """Whether Generate has actually produced a document for this quote.

    Download links off this: the column shows an attachment only when one was
    generated, rather than silently re-rendering a document nobody has seen.
    """
    try:
        return os.path.isfile(quote_pdf_path(quote_id))
    except OSError:
        return False


@router.get("/{quote_id}/download")
async def download_quote_doc(
    quote_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Serve the document produced by Generate — the stored attachment, not a
    fresh render, so what is downloaded is what was generated."""
    _blk = _price_block(current_user, 'crm_quotes', f"/crm/quotes/{quote_id}")   # Pricing Export (2026-11-03)
    if _blk is not None:
        return _blk
    quote = (await db.execute(select(CRMQuote).where(CRMQuote.id == quote_id))).scalar_one_or_none()
    if not quote:
        return RedirectResponse(url="/crm/quotes?error=Quote+not+found", status_code=302)

    path = quote_pdf_path(quote.id)
    if not os.path.isfile(path) and not await save_quote_pdf(db, quote):
        # quotes saved before auto-documents (2026-11-11) get theirs on first download
        return RedirectResponse(url=f"/crm/quotes/{quote_id}?error=Quote+document+could+not+be+made", status_code=302)
    return FileResponse(path, media_type="application/pdf",
                        filename=f"{quote.quote_number}.pdf")


# ── STATUS UPDATE ─────────────────────────────────────────────────────────────

@router.post("/{quote_id}/status")
async def update_status(
    request: Request,
    quote_id: str,
    new_status: str = Form(...),
    reason: str = Form(default=""),   # reopening an approved quote (2026-12-25)
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(select(CRMQuote).where(CRMQuote.id == quote_id))
    quote = result.scalar_one_or_none()
    if not quote:
        return RedirectResponse(url="/crm/quotes?error=Not+found", status_code=302)
    from utils.quote_numbers import QUOTE_STATUS_KEYS
    if new_status not in QUOTE_STATUS_KEYS:   # Added / Negotiation / Approved / Rejected / Expired (2026-11-10)
        return RedirectResponse(url=f"/crm/quotes/{quote_id}?error=Unknown+status", status_code=302)
    # Quote lock (2026-12-25): an approved quote changes only by an admin with a reason;
    # a deal's quote is approved through the deal's Quote approvals, never by its creator.
    from urllib.parse import quote_plus
    from services.deal_checks import is_admin, deal_of_quote, quote_approved, reset_quote_approvals
    _old_status, reason = quote.status, (reason or "").strip()[:500]
    if new_status == _old_status:
        return RedirectResponse(url=f"/crm/quotes/{quote_id}", status_code=302)
    _stop, (_dk, _deal) = None, await deal_of_quote(db, quote)
    if _old_status == "approved":
        if not is_admin(current_user):
            _stop = "This quote is approved and locked. Only an admin can reopen it"
        elif not reason:
            _stop = "Enter a reason to reopen an approved quote"
    elif new_status == "approved":
        if _deal is not None and not await quote_approved(db, _dk, _deal):
            _stop = "This quote is approved through the Quote approvals on its deal"
        elif _deal is None and quote.created_by == current_user.username:
            _stop = "You created this quote, so someone else has to approve it"
    if _stop:
        return RedirectResponse(url=f"/crm/quotes/{quote_id}?error={quote_plus(_stop)}", status_code=302)
    if _old_status == "approved" and _deal is not None and _deal.stage not in ("won", "lost", "payment", "received", "closed"):
        await reset_quote_approvals(db, _dk, _deal)
    quote.status = new_status
    if new_status == "negotiation" and not quote.sent_at:
        quote.sent_at = app_now()   # first time it went to the customer for negotiation
    from services.audit_engine import audit
    await audit(db, action="CRM_QUOTE_STATUS_CHANGED", user=current_user, table_name="crm_quotes",
                record_id=str(quote.id), old_value={"status": _old_status},
                new_value={"status": new_status, **({"reason": reason} if reason else {})}, request=request)
    await db.commit()
    return RedirectResponse(url=f"/crm/quotes/{quote_id}?success=Status+updated+to+{new_status}", status_code=302)


# ── LINK TO DEAL (quotes saved with "Create Deal Later", 2026-11-01) ──────────

@router.post("/{quote_id}/link-deal")
async def link_deal(
    request: Request, quote_id: str,
    deal_kind: str = Form(...),
    deal_id: str = Form(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from uuid import UUID as _U
    from services.audit_engine import audit
    from models.crm import CRMSourcingDeal
    try:
        quote = (await db.execute(select(CRMQuote).where(CRMQuote.id == _U(quote_id)))).scalar_one_or_none()
        did = _U(deal_id)
    except ValueError:
        quote = None
    if not quote:
        return RedirectResponse(url="/crm/quotes?error=Quote+not+found", status_code=302)
    model = CRMSourcingDeal if deal_kind == "supplier" else CRMSalesOpportunity
    deal = (await db.execute(select(model).where(model.id == did))).scalar_one_or_none()
    if not deal:
        return RedirectResponse(url=f"/crm/quotes/{quote_id}?error=Deal+not+found", status_code=302)
    await link_quote_to_deal(db, quote, "supplier" if deal_kind == "supplier" else "buyer", deal)
    num = getattr(deal, "deal_number", None) or getattr(deal, "opp_number", "")
    await audit(db, action="CRM_QUOTE_LINKED_TO_DEAL", user=current_user, table_name="crm_quotes",
                record_id=str(quote.id), new_value={"deal": num, "kind": deal_kind}, request=request)
    await save_quote_pdf(db, quote)   # the deal's entity may change the company block
    await db.commit()
    return RedirectResponse(url=f"/crm/quotes/{quote_id}?success=Linked+to+{num}", status_code=302)
