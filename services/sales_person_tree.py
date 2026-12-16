"""Sales Person filter as a Report-To tree (2026-12-16, Pankaj).

Like Dealer Management's India Zone dropdown: each manager, then the people
who report to them (indented), down every level. Ticking a manager ticks
their whole team (done in the page script from data-kids).

seller_tree(db, sellers) -> [(username, name, depth, [descendant usernames])]
`sellers` = the linked Sales Persons that have sales; managers without sales
of their own still appear so their team can be picked together.
"""
from sqlalchemy import select

from models.user import User


async def seller_tree(db, sellers):
    have = {u for u, _n in sellers}
    names = dict(sellers)
    rows = (await db.execute(select(User.username, User.full_name, User.reports_to))).all()
    boss = {r.username: r.reports_to for r in rows}
    full = {r.username: (r.full_name or r.username) for r in rows}
    # Everyone with sales, plus every manager above them.
    keep = set()
    for u in have:
        seen = set()
        while u and u not in seen:
            seen.add(u)
            keep.add(u)
            u = boss.get(u)
    kids = {}
    for u in keep:
        b = boss.get(u)
        if b in keep and b != u:
            kids.setdefault(b, []).append(u)
    label = lambda u: names.get(u) or full.get(u, u)
    for k in kids:
        kids[k].sort(key=lambda x: label(x).lower())
    roots = sorted((u for u in keep if boss.get(u) not in keep or boss.get(u) == u), key=lambda x: label(x).lower())
    out, done = [], set()

    def all_under(u, seen):
        res = []
        for c in kids.get(u, []):
            if c not in seen:
                seen.add(c)
                res.append(c)
                res += all_under(c, seen)
        return res

    def walk(u, depth):
        if u in done:
            return
        done.add(u)
        out.append((u, label(u), depth, all_under(u, {u})))
        for c in kids.get(u, []):
            walk(c, depth + 1)
    for r in roots:
        walk(r, 0)
    for u in sorted(keep - done, key=lambda x: label(x).lower()):   # loops in Report-To
        walk(u, 0)
    return out
