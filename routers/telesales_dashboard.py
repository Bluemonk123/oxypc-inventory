"""TeleSales Dashboard — Business Snapshot analysing Dealers, Device Requested
(TelecallerDispatchRequest), Sales List, and Returns. Moved out of the
Telecalling Dashboard into its own page."""
from utils.sales_person import counted_sale, real_sale
from templates_config import templates
from utils.timezone import app_now
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, case as sa_case, String as sa_String
from sqlalchemy.orm import selectinload
from database import get_db
from models.dealers import Dealer
from models.dispatch_request import TelecallerDispatchRequest
from models.dealer_quotation import DealerQuotation
from models.sales import Sale, Return
from models.user import User, UserRole
from auth.dependencies import get_current_user, require_module_perm

router = APIRouter(prefix="/telesales-dashboard", tags=["telesales-dashboard"])


@router.get("", response_class=HTMLResponse)
async def telesales_dashboard(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _perm: User = Depends(require_module_perm("telesales_dashboard", "enable")),
):
    today = app_now().date()

    # Admin + Sales Manager see the whole business; everyone else sees only
    # data tied to their own username (their dealers, their requests, their sales).
    is_manager_view = current_user.role in (UserRole.admin, UserRole.sales_manager)
    month_start = today.replace(day=1)

    # Sales Account Manager switcher (2026-12-10, Pankaj): someone who sees more
    # than their own data can narrow the whole dashboard to one Sales Account
    # Manager (custom role sales_account_manager) — ?sam=<username>.
    from utils.attendance_groups import is_group_manager, managed_usernames
    _rv0 = current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role)
    _my_team = None
    if _rv0 != "admin" and await is_group_manager(db, current_user.username):
        _my_team = set(await managed_usernames(db, current_user.username)) | {current_user.username}
    sam_users = []
    if is_manager_view or _my_team:
        _q = select(User).where(User.status == True, func.lower(func.cast(User.role, sa_String)) == "sales_account_manager")
        sam_users = [u for u in (await db.execute(_q.order_by(User.full_name))).scalars().all()
                     if _my_team is None or u.username in _my_team]
    sam = request.query_params.get("sam", "")
    if sam not in {u.username for u in sam_users}:
        sam = ""
    view_all = is_manager_view and not sam          # the per-card "everyone" switch below
    # A Sales Account Manager's data = theirs + everyone under them in Report To
    # (their salespeople), any depth (2026-12-10 fix: was the manager alone, so 0).
    from services.report_chain import subordinates as _subs
    # Same person, several logins (2026-12-10 fix): e.g. "Somesh Chauhan" has a
    # Sales Account Manager login and a Sales Manager login that his team reports
    # to. Every account with the same full name counts as that person.
    _nk = lambda t: " ".join((t or "").split()).lower()
    _by_full: dict = {}
    for _u, _f in (await db.execute(select(User.username, User.full_name))).all():
        _by_full.setdefault(_nk(_f) or _nk(_u), set()).add(_u)
    sam_teams = {}
    for u in sam_users:
        same = _by_full.get(_nk(u.full_name) or _nk(u.username), set()) | {u.username}
        tm = set(same)
        for acc in same:
            tm |= set(await _subs(db, acc))
        sam_teams[u.username] = tm
    scope_team = sam_teams[sam] if sam else {current_user.username}

    # Dealers
    dealer_q = select(func.count(Dealer.id))
    active_dealer_q = select(func.count(Dealer.id)).where(Dealer.status == "active")
    if not view_all:
        dealer_q = dealer_q.where(Dealer.assigned_to.in_(scope_team))
        active_dealer_q = active_dealer_q.where(Dealer.assigned_to.in_(scope_team))
    dealer_stats = {
        "total": int((await db.execute(dealer_q)).scalar() or 0),
        "active": int((await db.execute(active_dealer_q)).scalar() or 0),
    }

    # Device Requested (TelecallerDispatchRequest — raised from Ready to Sale)
    dr_stmt = select(
        func.count(TelecallerDispatchRequest.id),
        func.count(sa_case((TelecallerDispatchRequest.status == "requested", 1))),
        func.count(sa_case((TelecallerDispatchRequest.status == "approved", 1))),
    )
    if not view_all:
        dr_stmt = dr_stmt.where(TelecallerDispatchRequest.telecaller_username.in_(scope_team))
    dr_row = (await db.execute(dr_stmt)).one()
    device_request_stats = {
        "total":    int(dr_row[0] or 0),
        "pending":  int(dr_row[1] or 0),
        "approved": int(dr_row[2] or 0),
    }
    dr_list_stmt = (
        select(TelecallerDispatchRequest)
        .options(selectinload(TelecallerDispatchRequest.device))
        .order_by(TelecallerDispatchRequest.created_at.desc())
        .limit(8)
    )
    if not view_all:
        dr_list_stmt = dr_list_stmt.where(TelecallerDispatchRequest.telecaller_username.in_(scope_team))
    recent_device_requests = (await db.execute(dr_list_stmt)).scalars().all()

    # Sales List (today + month-to-date)
    sales_stmt = select(
        func.count(sa_case((func.date(Sale.sold_at) == today, 1))),
        func.coalesce(func.sum(sa_case((func.date(Sale.sold_at) == today, Sale.sale_price), else_=0)), 0),
        func.count(sa_case((Sale.sold_at >= month_start, 1))),
        func.coalesce(func.sum(sa_case((Sale.sold_at >= month_start, Sale.sale_price), else_=0)), 0),
    ).where(counted_sale())
    if not view_all:
        sales_stmt = sales_stmt.where(Sale.sold_by.in_(scope_team))
    sales_row = (await db.execute(sales_stmt)).one()
    sales_stats = {
        "today_count":   int(sales_row[0] or 0),
        "today_revenue": float(sales_row[1] or 0),
        "month_count":   int(sales_row[2] or 0),
        "month_revenue": float(sales_row[3] or 0),
    }
    recent_sales_stmt = select(Sale).where(real_sale()).order_by(Sale.sold_at.desc()).limit(8)
    if not view_all:
        recent_sales_stmt = recent_sales_stmt.where(Sale.sold_by.in_(scope_team))
    recent_sales = (await db.execute(recent_sales_stmt)).scalars().all()

    # Returns (month-to-date, tied back to the agent via Sale.sold_by)
    returns_count_stmt = (
        select(func.count(Return.id))
        .join(Sale, Return.sale_id == Sale.id)
        .where(Return.return_date >= month_start)
    )
    if not view_all:
        returns_count_stmt = returns_count_stmt.where(Sale.sold_by.in_(scope_team))
    returns_month_count = int((await db.execute(returns_count_stmt)).scalar() or 0)

    recent_returns_stmt = (
        select(Return, Sale)
        .join(Sale, Return.sale_id == Sale.id)
        .order_by(Return.return_date.desc())
        .limit(8)
    )
    if not view_all:
        recent_returns_stmt = recent_returns_stmt.where(Sale.sold_by.in_(scope_team))
    recent_returns = (await db.execute(recent_returns_stmt)).all()

    # Quotation Shared — most recent dealer quotations (read-only here; the
    # Confirm/Delete actions live on Dealer Management / Dealer Detail)
    quotations_stmt = (
        select(DealerQuotation)
        .join(Dealer, DealerQuotation.dealer_id == Dealer.id)
        .order_by(DealerQuotation.created_at.desc())
        .limit(20)
    )
    if not view_all:
        quotations_stmt = quotations_stmt.where(Dealer.assigned_to.in_(scope_team))
    recent_quotations = (await db.execute(quotations_stmt)).scalars().all()

    # Telecalling Quotations waiting for Level 1 approval (2026-11-10):
    # Added / Negotiation quotations raised by someone below this user in
    # Report To (any depth); admin sees all of them.
    from services.report_chain import subordinates
    _role = current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role)
    # Payment first (2026-12-11, Pankaj): a quotation reaches the Board only after
    # Verify Payment has recorded its Invoice / UTR.
    pending_stmt = (select(DealerQuotation)
                    .where(DealerQuotation.status.in_(["added", "negotiation"]),
                           DealerQuotation.payment_status == "done")
                    .order_by(DealerQuotation.created_at.desc()))
    if _role != "admin":
        _below = await subordinates(db, current_user.username)
        pending_stmt = pending_stmt.where(DealerQuotation.created_by.in_(_below or {"__none__"}))
    pending_quotations = (await db.execute(pending_stmt)).scalars().all()

    # ── Sales analysis (2026-11-12, Pankaj — layout from "Telecaller
    # Dashboard"): one month of sales, sent to the page as compact rows that
    # the page filters (Salesperson / Stock type / Brand) and charts itself.
    # Who the sales analysis covers (2026-11-12, Pankaj): admin → everyone; a
    # Group Config manager → only their team (every level down, plus
    # themselves); otherwise Sales Manager → everyone, anyone else → their own.
    _rv = _rv0
    team = None
    if _my_team:
        team = _my_team
    elif not is_manager_view:
        team = {current_user.username}
    # Entity filter (2026-11-12, Pankaj): the tags' entity; with no Entity in
    # the URL it opens on OxyPC + Renew Circuits (same default as Dashboard).
    from utils.master_data import entity_values, default_entity_selection
    if "entity" in request.query_params:
        entity_sel = request.query_params.get("entity", "")
    else:
        entity_sel = await default_entity_selection(db)
    entity_list = [e.strip() for e in entity_sel.split(",") if e.strip()]
    sales_data, month_options, month_sel = await _sales_month_data(
        db, request.query_params.get("month", ""), today, team,
        with_price=can_pricing(current_user), entities=entity_list)
    # SAM switcher: counts = invoices this month credited to each SAM's team; a
    # picked SAM narrows the rows (same month query, filtered here — no second query).
    _ru = sales_data.get("rep_user") or []
    def _rows_for(tm):   # row = [day, inv, party, rep, ...]
        reps = {i for i, u in enumerate(_ru) if u and u in tm}
        return [r for r in sales_data["rows"] if r[3] in reps]
    sam_counts = {u: len({r[1] for r in _rows_for(tm)}) for u, tm in sam_teams.items()}
    if sam:
        rows = _rows_for(sam_teams[sam])
        # Re-index the text lists to the rows kept, so invoice / filter counts match.
        cols = sales_data["cols"]          # ["day", inv, party, rep, ..., "price"]
        for ci in range(1, len(cols) - 1):
            c = cols[ci]
            used = sorted({r[ci] for r in rows})
            remap = {old: new for new, old in enumerate(used)}
            if c == "rep":
                sales_data["rep_info"] = [sales_data["rep_info"][o] for o in used]
                sales_data["rep_user"] = [_ru[o] for o in used]
            sales_data["dicts"][c] = [sales_data["dicts"][c][o] for o in used]
            for r in rows:
                r[ci] = remap[r[ci]]
        sales_data["rows"] = rows
        team = sam_teams[sam]
    # Call Log Performance card (2026-12-23, Pankaj): the picked month, narrowed to
    # the Sales Account Manager tab when one is picked.
    from datetime import date as _date
    from services.call_performance import call_performance
    _y, _m = (int(x) for x in month_sel.split("-"))
    calls = await call_performance(db, current_user, _date(_y, _m, 1), _date(_y, _m, sales_data["days"]),
                                   only=sam_teams[sam] if sam else None)
    sales_scope = ("all" if team is None else "team" if len(team) > 1 else "own")

    return templates.TemplateResponse("telesales/dashboard.html", {
        "sales_data": sales_data, "month_options": month_options, "month_sel": month_sel,
        "sales_scope": sales_scope, "calls": calls,
        "sam_users": sam_users, "sam": sam,
        # Salesperson multi-select (2026-12-10): names by units sold, most first.
        "rep_choices": [n for n, _ in sorted(
            ((sales_data["dicts"]["rep"][i], c) for i, c in __import__("collections").Counter(r[3] for r in sales_data["rows"]).items()),
            key=lambda t: -t[1])],
        "sam_base_qs": __import__("urllib.parse", fromlist=["urlencode"]).urlencode(
            [(k, v) for k, v in request.query_params.multi_items() if k != "sam"]),
        "sam_counts": sam_counts,
        "entity_choices": await entity_values(db), "entity_sel": entity_sel,
        "request": request,
        "current_user": current_user,
        "is_manager_view": is_manager_view,
        "dealer_stats": dealer_stats,
        "device_request_stats": device_request_stats,
        "recent_device_requests": recent_device_requests,
        "sales_stats": sales_stats,
        "recent_sales": recent_sales,
        "returns_month_count": returns_month_count,
        "recent_returns": recent_returns,
        "recent_quotations": recent_quotations,
        "pending_quotations": pending_quotations,
    })


def can_pricing(user) -> bool:
    from templates_config import templates as _t
    try:
        return bool(_t.env.globals["can"](user, "telesales_dashboard", "pricing"))
    except Exception:
        return False


# Stock type of a sold tag: As-is lot = it was sold from an As-Is sub-lot;
# Ready = a refurbished computer; Other = monitors, accessories and the rest.
_COMPUTER_TYPES = {"laptop", "desktop", "mini pc", "workstation", "all in one", "aio", "tablet", "server"}


def _stock_type(d) -> str:
    if (d.sub_lot_number or "").strip():
        return "As-is lot"
    return "Ready" if (d.device_type or "").strip().lower() in _COMPUTER_TYPES else "Other"


def _ram_bucket(gb) -> str:
    if not gb:
        return "None / —"
    for b in (32, 16, 8, 4):
        if gb >= b:
            return f"{b} GB" if b < 32 else "32 GB+"
    return "Below 4 GB"


def _ssd_bucket(d) -> str:
    gb = d.storage_gb or d.hdd_capacity_gb or 0
    if gb in (1, 2):          # entered as TB
        gb *= 1024
    if not gb:
        return "None"
    if gb >= 512:
        return "512 GB+"
    if gb >= 256:
        return "256 GB"
    if gb >= 128:
        return "128 GB"
    return "Below 128 GB"


def _cpu_label(d) -> str:
    c = (d.cpu or "").strip()
    if not c:
        return "Unlisted"
    g = (d.generation or "").strip()
    return f"{c.upper()} · {g.upper()}" if g else c.upper()


async def _sales_month_data(db, month: str, today, team, with_price: bool, entities=None):
    """Rows for one calendar month: [day, invoice, customer, salesperson,
    brand, model, category, stock type, cpu, ram, storage, price] with every
    text column as an index into its own list (like the source dashboard)."""
    from datetime import date, datetime as _dt
    from models.device import Device
    try:
        y, m = (int(x) for x in month.split("-"))
        start = date(y, m, 1)
    except Exception:
        start = today.replace(day=1)
    end = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
    # Month picker: the last 12 months.
    opts, cur = [], today.replace(day=1)
    for _ in range(12):
        opts.append((cur.strftime("%Y-%m"), cur.strftime("%B %Y")))
        cur = date(cur.year - (cur.month == 1), (cur.month - 2) % 12 + 1, 1)

    q = (select(Sale, Device).join(Device, Sale.device_id == Device.id)
         .where(counted_sale(), Sale.sold_at >= _dt.combine(start, _dt.min.time()),
                Sale.sold_at < _dt.combine(end, _dt.min.time()))
         .order_by(Sale.sold_at))
    if entities:
        q = q.where(Device.entity.in_(entities))
    urows = (await db.execute(select(User.username, User.full_name, User.reports_to))).all()
    names = {u: (f or u) for u, f, _ in urows}
    boss = {u: r for u, _, r in urows if r}
    # A typed Sales Person that spells a user's full name or username (ignoring
    # capitals and spaces) counts as that user even before it is linked on
    # the Sales report — old sales only have the typed name (2026-11-12).
    key = lambda t: " ".join((t or "").split()).lower()
    by_name = {}
    for u, f, _ in urows:
        by_name.setdefault(key(f), u)
        by_name.setdefault(key(u), u)
    by_name.pop("", None)

    if team is not None:
        # The team's sales: credited to one of them (linked Sales Person, or a
        # typed Sales Person that is one of their names), or — with no Sales
        # Person at all — recorded by one of them.
        from sqlalchemy import or_, and_
        typed = [k for k, u in by_name.items() if u in team]
        sp_key = func.lower(func.regexp_replace(func.trim(Sale.sales_person), r"\s+", " ", "g"))
        no_sp = or_(Sale.sales_person.is_(None), func.trim(Sale.sales_person) == "")
        q = q.where(or_(Sale.sales_person_username.in_(team),
                        and_(Sale.sales_person_username.is_(None), sp_key.in_(typed or ["\x00"])),
                        and_(Sale.sales_person_username.is_(None), no_sp, Sale.sold_by.in_(team))))
    rows = (await db.execute(q)).all()

    def depth(u):
        """Levels above this user in Report To (0 = top of the tree)."""
        n, seen = 0, {u}
        while boss.get(u) and boss[u] not in seen and n < 15:
            u = boss[u]; seen.add(u); n += 1
        return n
    cols = ["inv", "party", "rep", "make", "model", "cat", "mat", "cpu", "ram", "ssd", "ent"]
    dicts = {c: [] for c in cols}
    index = {c: {} for c in cols}

    def ix(c, v):
        v = (v or "").strip() or "—"
        i = index[c].get(v)
        if i is None:
            i = index[c][v] = len(dicts[c])
            dicts[c].append(v)
        return i

    out, rep_user = [], {}
    for sale, d in rows:
        # Salesperson: the linked user (Sales Person picked on the sale, or
        # linked on the Sales report), else the typed name, else who recorded it.
        if sale.sales_person_username:
            rep = names.get(sale.sales_person_username, sale.sales_person_username)
            rep_user.setdefault(rep, sale.sales_person_username)
        elif by_name.get(key(sale.sales_person)):
            u = by_name[key(sale.sales_person)]            # typed name = a user
            rep = names.get(u, u)
            rep_user.setdefault(rep, u)
        elif (sale.sales_person or "").strip():
            rep = sale.sales_person.strip()
        else:
            rep = names.get(sale.sold_by or "", sale.sold_by or "") or "Unassigned"
            if sale.sold_by in names:
                rep_user.setdefault(rep, sale.sold_by)
        out.append([
            sale.sold_at.day,
            ix("inv", (sale.invoice_no or "").strip() or sale.sale_number),
            ix("party", " ".join((sale.customer_name or "").split()) or "Walk-in"),
            ix("rep", rep),
            ix("make", (d.brand or "").strip() or "Unknown"),
            ix("model", (d.model or "").strip() or "Unknown"),
            ix("cat", (d.device_type or "").strip() or "Other"),
            ix("mat", _stock_type(d)),
            ix("cpu", _cpu_label(d)),
            ix("ram", _ram_bucket(d.ram_gb)),
            ix("ssd", _ssd_bucket(d)),
            ix("ent", d.entity),
            round(float(sale.sale_price or 0), 2) if with_price else 0,
        ])
    # Manager column (Report To) and hierarchy order for Salesperson
    # performance: [manager name, depth of the salesperson]; a typed name
    # that isn't linked to a user has no manager and sorts last.
    rep_info = []
    for rep in dicts["rep"]:
        u = rep_user.get(rep)
        if u:
            m = boss.get(u)
            rep_info.append([names.get(m, m) if m else "", depth(u)])
        else:
            rep_info.append(["", 99])
    days_in_month = (end - start).days
    return ({"cols": ["day"] + cols + ["price"], "dicts": dicts, "rows": out, "rep_info": rep_info,
             "rep_user": [rep_user.get(r, "") for r in dicts["rep"]],   # username per Salesperson (SAM switcher)
             "price": with_price, "year": start.year, "month": start.month,
             "days": days_in_month, "label": start.strftime("%B %Y")},
            opts, start.strftime("%Y-%m"))
