"""Line Item Master (2026-12-09, Pankaj): /line-item-master, three tabs —
Product Names, Service Names, Solution Names (models/line_item_master.py).

- Product Names mirror Product Master: one row per product, its name built as
  "<make> / <model> / <cpu> / <cpu gen> / <ram> / <storage>" and kept in step
  each time the tab opens. Name and the product itself are edited on Product
  Master; here people set Description, Category, Owner.
- Service / Solution Names are typed here; their Category lists are Master Data
  "service_category" / "solution_category".
- Owner = one user whose designation is Product / Service / Solution Owner;
  Manager = that owner's Reports To, read live (not stored).
Module "line_item_master" — OFF by default (DEFAULT_DISABLED_MODULES).
"""
from collections import Counter, defaultdict
import uuid

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_current_user, require_module_perm, verify_csrf
from database import get_db
from models.line_item_master import (LineItemMaster, KINDS, KIND_LABELS, OWNER_DESIGNATION, CATEGORY_MASTER)
from models.product_master import PMProduct
from models.user import User
from services.audit_engine import audit
from templates_config import templates

router = APIRouter()
MODULE = "line_item_master"
view_perm = require_module_perm(MODULE, "enable")


def product_name(p) -> str:
    """'<make> / <model> / <cpu> / <cpu gen> / <ram> / <storage>' (empty parts left out)."""
    parts = [p.make, p.model, p.cpu, p.cpu_gen, p.ram_size, p.storage_size]
    return " / ".join(str(x).strip() for x in parts if x and str(x).strip())[:400]


async def _model_categories(db) -> dict:
    """Most-used device category per model name on the tags (lower-case key)."""
    from models.device import Device
    rows = (await db.execute(
        select(Device.model, Device.device_type, func.count())
        .where(Device.model.isnot(None), Device.device_type.isnot(None), Device.is_trashed.isnot(True))
        .group_by(Device.model, Device.device_type))).all()
    tally = defaultdict(Counter)
    for m, t, n in rows:
        tally[(m or "").strip().lower()][t] += n
    return {k: c.most_common(1)[0][0] for k, c in tally.items() if c}


async def sync_products(db, user) -> None:
    """One Line Item Master row per Product Master product; names kept in step."""
    prods = (await db.execute(select(PMProduct))).scalars().all()
    have = {r.pm_product_id: r for r in (await db.execute(
        select(LineItemMaster).where(LineItemMaster.item_kind == "product"))).scalars().all() if r.pm_product_id}
    cats = None
    changed = False
    taken = {r.name for r in have.values()}
    for p in prods:
        nm = product_name(p) or p.product_name
        row = have.get(p.id)
        if row is None:
            if nm in taken:     # two products with the same parts: keep the first, mark the second
                nm = f"{nm} ({p.sku or str(p.id)[:6]})"[:400]
            if cats is None:
                cats = await _model_categories(db)
            db.add(LineItemMaster(item_kind="product", name=nm, pm_product_id=p.id,
                                  category=cats.get((p.model or "").strip().lower()),
                                  created_by=getattr(user, "username", None)))
            taken.add(nm); changed = True
        elif row.name != nm and nm not in taken:
            taken.discard(row.name); row.name = nm; taken.add(nm); changed = True
    if changed:
        await db.commit()


def _category_options(kind: str) -> list:
    from utils.master_data import master_options
    if kind == "product":
        from services.quote_lines import options
        return options()["device_category"]
    return master_options(CATEGORY_MASTER[kind]) or []


def _spec_options() -> dict:
    """Add Product dropdowns, from Master Data -> Dropdown Configuration."""
    from utils.master_data import master_options
    return {"brand": master_options("brand") or [], "cpu": master_options("processor_series") or [],
            "cpu_gen": master_options("generation") or [], "ram": master_options("ram_size") or [],
            "storage": master_options("storage_size") or []}


async def _model_map(db) -> dict:
    """{brand: [model names]} from Master Data "Product Model Names" (parent = brand)."""
    from models.master import MasterData
    out = {}
    for v, par in (await db.execute(select(MasterData.value, MasterData.parent).where(
            MasterData.category == "product_model_name", MasterData.is_active.isnot(False))
            .order_by(MasterData.value))).all():
        out.setdefault((par or "").strip(), []).append(v)
    return out


async def _owners(db, me=None) -> dict:
    """Users per designation (active), with their manager. `me` (the signed-in user) is
    added to every list: the Owner defaults to the person adding the record (2026-12-10)."""
    users = (await db.execute(select(User).where(User.status.isnot(False)))).scalars().all()
    names = {u.username: (u.full_name or u.username) for u in users}
    out = {k: [] for k in KINDS}
    for u in users:
        d = (u.designation or "").strip().lower()
        for k, label in OWNER_DESIGNATION.items():
            if d == label.lower():
                out[k].append({"u": u.username, "n": names[u.username],
                               "m": u.reports_to, "mn": names.get(u.reports_to, u.reports_to) if u.reports_to else None})
    for k in out:
        if me is not None and not any(o["u"] == me.username for o in out[k]):
            out[k].append({"u": me.username, "n": names.get(me.username, me.username),
                           "m": me.reports_to, "mn": names.get(me.reports_to, me.reports_to) if me.reports_to else None})
        out[k].sort(key=lambda x: x["n"].lower())
    return out


@router.get("/line-item-master", response_class=HTMLResponse)
async def line_item_master(request: Request, tab: str = "product",
                           db: AsyncSession = Depends(get_db), current_user: User = Depends(view_perm)):
    if tab not in KINDS:
        tab = "product"
    await sync_products(db, current_user)
    rows = (await db.execute(select(LineItemMaster).order_by(LineItemMaster.name))).scalars().all()
    users = {u.username: u for u in (await db.execute(select(User))).scalars().all()}
    names = {k: (u.full_name or u.username) for k, u in users.items()}
    by_kind = {k: [] for k in KINDS}
    pms = {p.id: p for p in (await db.execute(select(PMProduct))).scalars().all()}
    for r in rows:
        if r.item_kind not in by_kind:
            continue
        o = users.get(r.owner_username) if r.owner_username else None
        mgr = o.reports_to if o else None
        by_kind[r.item_kind].append({"r": r, "owner": names.get(r.owner_username, r.owner_username) if r.owner_username else None,
                                     "manager": names.get(mgr, mgr) if mgr else None,
                                     "pm": pms.get(r.pm_product_id) if r.pm_product_id else None})
    return templates.TemplateResponse("line_item_master/list.html", {
        "request": request, "current_user": current_user, "tab": tab, "by_kind": by_kind,
        "kinds": KINDS, "labels": KIND_LABELS, "designations": OWNER_DESIGNATION,
        "owners": await _owners(db, current_user), "me": current_user.username, "cat_opts": {k: _category_options(k) for k in KINDS},
        "spec_opts": _spec_options(), "model_map": await _model_map(db),
    })


def _back(kind, msg=None, err=None):
    from urllib.parse import quote
    q = f"/line-item-master?tab={kind}"
    if msg:
        q += "&msg=" + quote(msg)
    if err:
        q += "&error=" + quote(err)
    return RedirectResponse(q, status_code=303)


@router.post("/line-item-master/save", dependencies=[Depends(verify_csrf)])
async def save_line_item(request: Request, item_id: str = Form(""), item_kind: str = Form(...),
                         name: str = Form(""), description: str = Form(""), category: str = Form(""),
                         owner_username: str = Form(""),
                         db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    from models.role_permissions import has_perm
    kind = item_kind if item_kind in KINDS else None
    if not kind:
        return _back("product", err="Unknown line item type.")
    row = None
    if item_id:
        try:
            row = await db.get(LineItemMaster, uuid.UUID(item_id))
        except ValueError:
            row = None
        if row is None or row.item_kind != kind:
            return _back(kind, err="That line item no longer exists.")
    role = getattr(current_user.role, "value", current_user.role)
    if not has_perm(str(role), MODULE, "edit" if row else "add"):
        return _back(kind, err="You don't have rights to do that.")
    name = " ".join((name or "").split())[:400]
    if kind == "product" and row is None:
        return _back(kind, err="Product Names come from Product Master.")
    if kind != "product":
        if not name:
            return _back(kind, err="Name is required.")
        clash = (await db.execute(select(LineItemMaster.id).where(
            LineItemMaster.item_kind == kind, func.lower(LineItemMaster.name) == name.lower(),
            *( [LineItemMaster.id != row.id] if row else [] )))).first()
        if clash:
            return _back(kind, err=f"A {KIND_LABELS[kind]} Name \"{name}\" already exists.")
    owner = (owner_username or "").strip() or None
    if owner:
        allowed = {o["u"] for o in (await _owners(db, current_user))[kind]} | ({row.owner_username} if row and row.owner_username else set())
        if owner not in allowed:
            return _back(kind, err=f"Owner must be a user with the {OWNER_DESIGNATION[kind]} designation.")
    cat = (category or "").strip()[:100] or None
    old = None
    if row is None:
        row = LineItemMaster(item_kind=kind, name=name, created_by=current_user.username)
        db.add(row)
    else:
        old = {"name": row.name, "description": row.description, "category": row.category, "owner": row.owner_username}
        if kind != "product":
            row.name = name
    row.description = (description or "").strip() or None
    row.category = cat
    row.owner_username = owner
    await db.flush()
    await audit(db, "LINE_ITEM_EDIT" if old else "LINE_ITEM_ADD", user=current_user, table_name="line_item_master",
                record_id=str(row.id), old_value=old,
                new_value={"kind": kind, "name": row.name, "description": row.description, "category": row.category, "owner": owner},
                request=request)
    await db.commit()
    return _back(kind, msg=f"{KIND_LABELS[kind]} Name saved.")


@router.post("/line-item-master/add-product", dependencies=[Depends(verify_csrf)])
async def add_product(request: Request, item_id: str = Form(""), brand: str = Form(""), model: str = Form(""), cpu: str = Form(""),
                      cpu_gen: str = Form(""), ram: str = Form(""), storage: str = Form(""),
                      description: str = Form(""), category: str = Form(""), owner_username: str = Form(""),
                      db: AsyncSession = Depends(get_db),
                      current_user: User = Depends(get_current_user)):
    """Add or edit a Product Name (2026-12-09, Pankaj): the six parts are picked from Master
    Data; the product is created / updated in Product Master (one source of truth), and its
    Line Item Master row gets the name, description, category and owner. Edit (item_id)
    needs the Edit tick."""
    from models.role_permissions import has_perm
    row = None
    if not has_perm(str(getattr(current_user.role, "value", current_user.role)), MODULE, "edit" if item_id else "add"):
        return _back("product", err="You don't have rights to do that.")
    if item_id:
        try:
            row = await db.get(LineItemMaster, uuid.UUID(item_id))
        except ValueError:
            row = None
        if row is None or row.item_kind != "product":
            return _back("product", err="That Product Name no longer exists.")
    vals = {k: " ".join((v or "").split())[:100] for k, v in
            (("make", brand), ("model", model), ("cpu", cpu), ("cpu_gen", cpu_gen), ("ram_size", ram), ("storage_size", storage))}
    missing = [lbl for k, lbl in (("make", "Brand"), ("model", "Model Name"), ("cpu", "CPU"), ("cpu_gen", "CPU Gen"),
                                  ("ram_size", "RAM"), ("storage_size", "Storage")) if not vals[k]]
    if missing:
        return _back("product", err="Select " + ", ".join(missing) + ".")
    from types import SimpleNamespace
    name = product_name(SimpleNamespace(**vals))
    same = (await db.execute(select(PMProduct).where(
        func.lower(PMProduct.make) == vals["make"].lower(), func.lower(PMProduct.model) == vals["model"].lower(),
        func.lower(PMProduct.cpu) == vals["cpu"].lower(), func.lower(PMProduct.cpu_gen) == vals["cpu_gen"].lower(),
        func.lower(func.coalesce(PMProduct.ram_size, "")) == vals["ram_size"].lower(),
        func.lower(func.coalesce(PMProduct.storage_size, "")) == vals["storage_size"].lower()))).scalars().first()
    if same and not (row and same.id == row.pm_product_id):
        return _back("product", err=f"Product \"{name}\" already exists.")
    owner = (owner_username or "").strip() or None
    if owner and owner not in {o["u"] for o in (await _owners(db, current_user))["product"]} and not (row and owner == row.owner_username):
        return _back("product", err="Owner must be a user with the Product Owner designation.")
    # Product Master keeps its own key "Make/Model/CPU/CPU Gen" when free; a second
    # RAM / Storage variant of the same key gets the full six-part name instead.
    from models.product_master import build_product_name
    async def pm_key(exclude=None):
        for cand in (build_product_name(vals["make"], vals["model"], vals["cpu"], vals["cpu_gen"]), name):
            q = select(PMProduct.id).where(func.lower(PMProduct.product_name) == cand.lower())
            if exclude is not None:
                q = q.where(PMProduct.id != exclude)
            if not (await db.execute(q)).first():
                return cand
        return None
    if row is not None:
        pm = await db.get(PMProduct, row.pm_product_id) if row.pm_product_id else None
        old = {"name": row.name, "description": row.description, "category": row.category, "owner": row.owner_username}
        if pm is None:
            from models.product_master import new_sku
            taken = set((await db.execute(select(PMProduct.sku).where(PMProduct.sku.isnot(None)))).scalars().all())
            key = await pm_key()
            if key is None:
                return _back("product", err=f"Product \"{name}\" already exists in Product Master.")
            pm = PMProduct(created_by=current_user.username, sku=new_sku(taken), product_name=key, **vals)
            db.add(pm); await db.flush(); row.pm_product_id = pm.id
        else:
            parts_changed = any((getattr(pm, k) or "") != v for k, v in vals.items())
            if parts_changed:
                key = await pm_key(exclude=pm.id)
                if key is None:
                    return _back("product", err=f"Product \"{name}\" already exists in Product Master.")
                for k, v in vals.items():
                    setattr(pm, k, v)
                pm.product_name = key
        row.name = name
        row.description = (description or "").strip() or None
        row.category = (category or "").strip()[:100] or None
        row.owner_username = owner
        await audit(db, "LINE_ITEM_EDIT", user=current_user, table_name="line_item_master", record_id=str(row.id),
                    old_value=old, new_value={"kind": "product", "name": name, "category": row.category, "owner": owner},
                    request=request)
        await db.commit()
        return _back("product", msg=f"Product Name \"{name}\" saved (Product Master updated too).")
    from models.product_master import new_sku
    taken = set((await db.execute(select(PMProduct.sku).where(PMProduct.sku.isnot(None)))).scalars().all())
    key = await pm_key()
    if key is None:
        return _back("product", err=f"Product \"{name}\" already exists in Product Master.")
    pm = PMProduct(created_by=current_user.username, sku=new_sku(taken), product_name=key, **vals)
    db.add(pm)
    await db.flush()
    row = LineItemMaster(item_kind="product", name=name, pm_product_id=pm.id,
                         description=(description or "").strip() or None,
                         category=(category or "").strip()[:100] or None, owner_username=owner,
                         created_by=current_user.username)
    db.add(row)
    await db.flush()
    await audit(db, "LINE_ITEM_ADD", user=current_user, table_name="line_item_master", record_id=str(row.id),
                new_value={"kind": "product", "name": name, "pm_product_id": str(pm.id), "category": row.category, "owner": owner},
                request=request)
    await db.commit()
    return _back("product", msg=f"Product Name \"{name}\" added (also in Product Master).")


@router.post("/line-item-master/reload-products", dependencies=[Depends(verify_csrf)])
async def reload_products(request: Request, db: AsyncSession = Depends(get_db),
                          current_user: User = Depends(require_module_perm(MODULE, "add"))):
    """Product Names "Reload" (2026-12-11, Pankaj): works like Master Data → Product
    Model Names → Reload. Every Make + Model on the tags whose model is not in the
    list yet is added as "<Make> / <Model>", with its Category (the tags' most-used
    device type). A model already in the list (the model part of a Product Name,
    under any Make, capitals / spaces / punctuation ignored) is skipped; nothing is
    changed or removed."""
    from services.model_names import tag_models
    from utils.model_name import model_key
    from sqlalchemy.exc import IntegrityError
    rows = (await db.execute(select(LineItemMaster).where(LineItemMaster.item_kind == "product"))).scalars().all()
    def _model_part(name):
        bits = [b.strip() for b in (name or "").split(" / ")]
        return model_key(bits[1] if len(bits) > 1 else bits[0])
    have = {_model_part(r.name) for r in rows}
    names_taken = {(r.name or "").lower() for r in rows}
    added, seen = [], set()
    for key, v in sorted((await tag_models(db)).items(), key=lambda kv: ((kv[1]["make"] or "~").lower(), kv[1]["name"].lower())):
        mk = model_key(v["name"])
        if not mk or mk in have or mk in seen:
            continue
        seen.add(mk)
        name = " / ".join(x for x in [v["make"], v["name"]] if x)[:400]
        if name.lower() in names_taken:
            continue
        try:
            async with db.begin_nested():
                db.add(LineItemMaster(item_kind="product", name=name, category=(v["category"] or None) and v["category"][:100],
                                      created_by=current_user.username))
                await db.flush()
        except IntegrityError:
            continue
        added.append(name)
    await audit(db, "LINE_ITEM_RELOAD", user=current_user, table_name="line_item_master",
                record_id=f"{len(added)} products", new_value={"added": added[:3000], "count": len(added)},
                request=request)
    await db.commit()
    if added:
        return _back("product", msg=f"{len(added):,} new Product Name(s) from the tags added; "
                                    f"{len(have):,} already in the list were skipped.")
    return _back("product", msg="Nothing new — every model on the tags is already in Product Names.")


@router.post("/line-item-master/{item_id}/toggle", dependencies=[Depends(verify_csrf)])
async def toggle_line_item(item_id: str, request: Request, db: AsyncSession = Depends(get_db),
                           current_user: User = Depends(require_module_perm(MODULE, "edit"))):
    try:
        row = await db.get(LineItemMaster, uuid.UUID(item_id))
    except ValueError:
        row = None
    if row is None:
        return _back("product", err="That line item no longer exists.")
    row.is_active = not row.is_active
    await audit(db, "LINE_ITEM_TOGGLE", user=current_user, table_name="line_item_master", record_id=str(row.id),
                new_value={"is_active": row.is_active, "name": row.name}, request=request)
    await db.commit()
    return _back(row.item_kind, msg=f"{row.name} {'activated' if row.is_active else 'deactivated'}.")


@router.post("/line-item-master/{item_id}/delete", dependencies=[Depends(verify_csrf)])
async def delete_line_item(item_id: str, request: Request, db: AsyncSession = Depends(get_db),
                           current_user: User = Depends(require_module_perm(MODULE, "delete"))):
    from models.crm import CRMQuoteItem
    try:
        row = await db.get(LineItemMaster, uuid.UUID(item_id))
    except ValueError:
        row = None
    if row is None:
        return _back("product", err="That line item no longer exists.")
    kind = row.item_kind
    if kind == "product":
        return _back(kind, err="Product Names follow Product Master; remove the product there, or deactivate it here.")
    used = (await db.execute(select(func.count()).select_from(CRMQuoteItem).where(CRMQuoteItem.line_item_id == row.id))).scalar()
    if used:
        return _back(kind, err=f"{row.name} is used on {used} quotation line(s); deactivate it instead.")
    await audit(db, "LINE_ITEM_DELETE", user=current_user, table_name="line_item_master", record_id=str(row.id),
                old_value={"kind": kind, "name": row.name, "category": row.category, "owner": row.owner_username},
                request=request)
    await db.delete(row)
    await db.commit()
    return _back(kind, msg="Deleted.")


@router.get("/line-item-master/api/options")
async def line_item_options(kind: str = "product", db: AsyncSession = Depends(get_db),
                            current_user: User = Depends(get_current_user)):
    """Active names of one kind for the CRM quotation line picker."""
    if kind not in KINDS:
        return JSONResponse([])
    if kind == "product":
        await sync_products(db, current_user)
    rows = (await db.execute(select(LineItemMaster).where(
        LineItemMaster.item_kind == kind, LineItemMaster.is_active.isnot(False)).order_by(LineItemMaster.name))).scalars().all()
    return JSONResponse([{"id": str(r.id), "name": r.name, "category": r.category or ""} for r in rows])
