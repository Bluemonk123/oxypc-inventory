"""Shared salesperson helpers."""
async def sales_person_options(db) -> list[str]:
    """Distinct salespeople already recorded, for the New Sale datalist.

    A suggestion list, not a constraint: the field stays free text so a new
    starter can be credited immediately. Its job is to stop the same person
    being entered as "Manoj", "manoj" and "Manoj " and fragmenting reports.
    Draws from BOTH sale types so either form suggests the full set.
    """
    from sqlalchemy import select, union
    from models.sales import Sale
    from models.part_sales import PartSale
    a = (await db.execute(select(Sale.sales_person).where(Sale.sales_person.isnot(None)).distinct())).scalars().all()
    b = (await db.execute(select(PartSale.sales_person).where(PartSale.sales_person.isnot(None)).distinct())).scalars().all()
    return sorted({x.strip() for x in list(a) + list(b) if x and x.strip()})


async def sales_person_user_options(db) -> list[tuple[str, str]]:
    """Active users for the Sales Person dropdown (2026-11-12):
    [(username, "Full Name (username)")], by name."""
    from sqlalchemy import select
    from models.user import User
    rows = (await db.execute(select(User.username, User.full_name).where(User.status.isnot(False)))).all()
    out = [(u, f"{(f or u).strip()} ({u})" if (f or "").strip() and f.strip() != u else u) for u, f in rows]
    return sorted(out, key=lambda x: x[1].lower())


async def resolve_sales_person(db, username: str, typed: str = ""):
    """(name, username) to store on a sale. A picked user wins (name = their
    full name); otherwise the typed text, unlinked."""
    from sqlalchemy import select
    from models.user import User
    username = (username or "").strip()
    if username:
        u = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
        if u:
            return ((u.full_name or u.username).strip()[:100], u.username)
    t = (typed or "").strip()
    return (t[:100] or None, None)


async def linked_name_map(db) -> dict:
    """{username: full name} for showing a linked Sales Person (2026-11-12)."""
    from sqlalchemy import select
    from models.user import User
    return {u: (f or u).strip() for u, f in (await db.execute(select(User.username, User.full_name))).all()}


def sales_person_display(sale, names: dict) -> str:
    """A linked sale shows the user's full name; an unlinked one its typed text."""
    u = getattr(sale, "sales_person_username", None)
    if u:
        return names.get(u, u)
    return (getattr(sale, "sales_person", None) or "").strip()


# ── Internal Only (2026-11-18, Pankaj) ───────────────────────────────────────
# A sale recorded with "Internal Only" ticked is an inter-company sale to a
# sister company: the Sale row is saved (invoice from the selling entity) but
# the tag is NOT marked Sold, so after a ReGRN to the buyer's GRN the buyer
# sells it on. Marker: sales_person == "Internal Only" with no linked user.
INTERNAL_SALES_PERSON = "Internal Only"


def is_internal_sale(sale) -> bool:
    return ((getattr(sale, "sales_person", None) or "").strip() == INTERNAL_SALES_PERSON
            and not getattr(sale, "sales_person_username", None))


def not_internal_sale():
    """SQL: the sale is not an Internal Only (inter-company) sale."""
    from sqlalchemy import func, or_
    from models.sales import Sale
    return or_(Sale.sales_person.is_(None), func.trim(Sale.sales_person) != INTERNAL_SALES_PERSON,
               Sale.sales_person_username.isnot(None))


EXTERNAL_RETURN_SALE_NOTE = "Placeholder sale — External Tag return"
CREDIT_NOTE_SALE_NOTE = "Placeholder sale — Credit Note tag"      # made until 2026-10-22


def real_sale():
    """SQL: not a ₹0 record that only holds a return's details (2026-12-31, Pankaj).
    Left out of sales lists, counts and reports:
      * External Tag return — the tag was never sold here (it is in RMA Devices).
      * Older Credit Note record whose credit note is not finished: at Payment
        Invoice Done it gets Payment Mode "Credit Note" and is a Credit Note sale.
    Normal, Replaced (₹0) and Credit Note (₹0) sales all stay. The records stay in
    the database: Ready to Dispatch copies the customer from them, and that new
    sale shows. Given a price later, a record counts as a sale."""
    from sqlalchemy import and_, func, not_, or_
    from models.sales import Sale
    note = func.coalesce(Sale.notes, "")
    return or_(func.coalesce(Sale.sale_price, 0) > 0,
               and_(not_(note.like(EXTERNAL_RETURN_SALE_NOTE + "%")),
                    or_(not_(note.like(CREDIT_NOTE_SALE_NOTE + "%")),
                        func.coalesce(Sale.payment_mode, "") == "Credit Note")))


RESALE_NOTE = "Re-sale after customer return (Return "


def is_repaired_sale(sale) -> bool:
    """The same laptop handed back to its customer after repair (Ready to
    Dispatch) — not a new sale. An RMA replacement tag's sale has the same note
    plus "— replacement for <tag>" and is a Replaced sale instead."""
    n = sale.notes or ""
    return n.startswith(RESALE_NOTE) and "— replacement for " not in n


def repaired_sale():
    """SQL for is_repaired_sale."""
    from sqlalchemy import and_, func, not_
    from models.sales import Sale
    n = func.coalesce(Sale.notes, "")
    return and_(n.like(RESALE_NOTE + "%"), not_(n.like("%— replacement for %")))


def counted_sale():
    """SQL: a sale that counts in sold totals, revenue and P&L (2026-12-31,
    Pankaj): a real sale, and not the ₹0 row of a repaired laptop handed back to
    its customer — its first sale already carries the price. Hand-back rows from
    before that date still carry the full price and count until the admin sets
    them to ₹0 (Data Fixes -> Repaired laptops counted twice)."""
    from sqlalchemy import and_, func, not_
    from models.sales import Sale
    return and_(real_sale(), not_(and_(repaired_sale(), func.coalesce(Sale.sale_price, 0) == 0)))


def handed_back_return():
    """SQL: this Return's laptop was repaired and handed back at ₹0, so its first
    sale stands and Lot P&L must not take the money off."""
    from sqlalchemy import String, cast, exists, func
    from sqlalchemy.orm import aliased
    from models.sales import Return, Sale
    s = aliased(Sale)
    return exists().where(s.device_id == Return.device_id, func.coalesce(s.sale_price, 0) == 0,
                          s.notes == RESALE_NOTE + cast(Return.id, String) + ")").correlate(Return)


def back_for_repair_sale():
    """SQL: this sale's laptop came back for repair and is still with us
    (2026-12-31, Pankaj). Ends when it is handed back, replaced or stocked in."""
    from sqlalchemy import func, select
    from models.device import Device, DeviceStage as S
    from models.sales import Return, Sale
    return Sale.id.in_(
        select(Return.sale_id).join(Device, Device.id == Return.device_id)
        .where(Return.sale_id.isnot(None), Return.cn_stage.is_(None),
               func.coalesce(Return.approval_status, "") != "rejected",
               func.coalesce(Return.action_taken, "") != "stock_in_only",
               Device.return_status == True,  # noqa: E712
               func.coalesce(Device.tag_return_status, "Return for Repair") == "Return for Repair",
               Device.current_stage.notin_([S.sold, S.scrapped, S.scrap_for_sale, S.ready_to_sale]))
        .correlate(None))


async def internal_buyer_options(db) -> list[dict]:
    """Buyer entities for an Internal Only sale (2026-11-18, Pankaj): each
    Master Data entity with its Company Settings row (matched by
    company_entity) so the sale form can autofill the customer's phone,
    address and state. An entity without a company row is still listed, with
    blank details. Saved as Customer Name: the company name, else the entity."""
    from sqlalchemy import select
    from models.company import Company
    from utils.master_data import entity_values
    companies = {}
    for c in (await db.execute(select(Company).where(Company.is_active == True)
                               .order_by(Company.created_at))).scalars().all():
        if (c.company_entity or "").strip():
            companies.setdefault(c.company_entity.strip().lower(), c)
    out = []
    for ent in await entity_values(db):
        c = companies.get((ent or "").strip().lower())
        out.append({
            "entity": ent,
            "name": ((c.company_name if c else "") or ent).strip(),
            "phone": (c.company_phone if c else "") or "",
            "address": (c.company_address if c else "") or "",
            "state": (c.company_state if c else "") or "",
        })
    return out
