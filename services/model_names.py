"""Make + Model Name + Category of every model on the tags (2026-12-11, Pankaj).

Shared by the two Reload buttons: Master Data → Product Model Names and Line
Item Master → Product Names. The model is named the way the Data Fixes
"Product Model Name" card names it (capitals / spaces / punctuation ignored
when comparing); the Make is the matching "Device Brands" value (else the
tags' most-used spelling); the Category is the tags' most-used device type."""
from collections import Counter, defaultdict

from sqlalchemy import select, func


async def tag_models(db) -> dict:
    """{(make_key, model_key): {"make", "name", "category"}} — one per Make + Model."""
    from models.device import Device
    from models.master import MasterData
    from utils.model_name import OVERRIDE_CATEGORY, canonical_map, model_key, overrides_from, tidy
    rows = (await db.execute(
        select(Device.brand, Device.model, Device.device_type, Device.sub_category, func.count())
        .where(Device.model.isnot(None), Device.is_trashed.isnot(True))
        .group_by(Device.brand, Device.model, Device.device_type, Device.sub_category))).all()
    typed = (await db.execute(select(MasterData.value).where(
        MasterData.category == OVERRIDE_CATEGORY, MasterData.is_active.isnot(False)))).scalars().all()
    names = canonical_map([(m, n) for _b, m, _t, _s, n in rows], overrides_from(typed))
    brands = {model_key(v): v for v in (await db.execute(
        select(MasterData.value).where(MasterData.category == "brand"))).scalars().all()}
    seen_make: dict = defaultdict(Counter)
    for b, _m, _t, _s, n in rows:
        t = tidy(b)
        if t:
            seen_make[model_key(t)][t] += int(n or 0)

    def _make(b):
        k = model_key(tidy(b) or "")
        if not k:
            return None
        return brands.get(k) or seen_make[k].most_common(1)[0][0]

    cats: dict = defaultdict(Counter)
    out: dict = {}
    for b, m, dtype, sub, n in rows:
        mk = model_key(tidy(m) or "")
        if not (mk and names.get(mk)):
            continue
        make = _make(b)
        key = (model_key(make or ""), model_key(names[mk]))
        out.setdefault(key, {"make": make, "name": names[mk], "category": None})
        c = (dtype or sub or "").strip().title()
        if c:
            cats[key][c] += int(n or 0)
    for key, v in out.items():
        if cats[key]:
            v["category"] = cats[key].most_common(1)[0][0]
    return out
