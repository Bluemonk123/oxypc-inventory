"""Call Log Performance card (2026-12-23, Pankaj): calls per team member, split by
outcome, on the TeleSales Dashboard and the Telecalling page.

Who sees it: Admin and Sales Manager (everyone's calls) and anybody with people
below them in Report To or in an attendance group they manage (their own calls
and their team's, every level down). Others don't get the card.

Rows: whoever logged a call in the period, plus active people who called in the
30 days before its end but not in it (0 calls)."""
from datetime import datetime, time, timedelta

from sqlalchemy import func, select

from models.dealers import Dealer, DealerCall
from models.user import User, UserRole
from utils.call_outcomes import OUTCOME_LABELS, normalize_outcome

COLORS = {"interested": "#0f7a37", "details_sent": "#0aa2c0", "order_placed": "#0d6efd", "callback": "#fd7e14", "followup": "#b8860b",
          "no_requirement": "#8b5cf6", "language_barrier": "#d63384", "busy": "#20c997", "not_interested": "#dc3545",
          "not_connected": "#6c757d", "invalid_number": "#343a40", "": "#ced4da"}
ORDER = ["interested", "details_sent", "order_placed", "callback", "followup", "no_requirement", "language_barrier", "busy",
         "not_interested", "not_connected"]


async def card_scope(db, user):
    """(may see the card, usernames or None for everyone)."""
    if user.role in (UserRole.admin, UserRole.sales_manager):
        return True, None
    from services.report_chain import subordinates
    from utils.attendance_groups import managed_usernames
    below = set(await subordinates(db, user.username)) | set(await managed_usernames(db, user.username))
    return bool(below - {user.username}), below | {user.username}


async def call_performance(db, user, start, end, only=None, where=()):
    """Card data for start..end (dates, both included), or None when the user may
    not see it. only = usernames to narrow to (a Sales Account Manager's team, an
    Agent); where = the page's other call / dealer filters."""
    ok, scope = await card_scope(db, user)
    if not ok:
        return None
    if only is not None:
        scope = set(only) if scope is None else scope & set(only)
    a, b = datetime.combine(start, time.min), datetime.combine(end + timedelta(days=1), time.min)

    def q(*cols):
        s = select(*cols).select_from(DealerCall).join(Dealer, DealerCall.dealer_id == Dealer.id).where(Dealer.trashed_at.is_(None))
        return s if scope is None else s.where(DealerCall.called_by.in_(sorted(scope)))
    people, keys = {}, {}
    for who, raw, n in (await db.execute(q(DealerCall.called_by, DealerCall.call_outcome, func.count(DealerCall.id))
                                         .where(DealerCall.call_date >= a, DealerCall.call_date < b, *where)
                                         .group_by(DealerCall.called_by, DealerCall.call_outcome))).all():
        k = normalize_outcome(raw)
        p = people.setdefault(who or "", {})
        p[k] = p.get(k, 0) + int(n)
        keys[k] = keys.get(k, 0) + int(n)
    users = {u: (f or u, r, st) for u, f, r, st in (await db.execute(
        select(User.username, User.full_name, User.reports_to, User.status))).all()}
    if not where:                        # nobody "missing" when the page is searched by dealer or city
        for who in (await db.execute(q(DealerCall.called_by).where(DealerCall.call_date >= b - timedelta(days=31), DealerCall.call_date < b)
                                     .distinct())).scalars().all():
            if who and who not in people and users.get(who, ("", "", False))[2]:
                people[who] = {}
    order = [k for k in ORDER if k in keys] + sorted(k for k in keys if k and k not in ORDER) + ([""] if "" in keys else [])
    rows = []
    for who, c in people.items():
        name, boss, _st = users.get(who, (who or "Unknown", None, True))
        rows.append({"username": who, "name": name, "report_to": users.get(boss, (boss or "",))[0] if boss else "",
                     "counts": c, "total": sum(c.values())})
    rows.sort(key=lambda r: (-r["total"], r["name"].lower()))
    return {"rows": rows, "totals": keys, "total": sum(keys.values()), "from": start.isoformat(), "to": end.isoformat(),
            "outcomes": [{"key": k, "label": OUTCOME_LABELS.get(k) or (k.replace("_", " ").title() if k else "No Outcome"),
                          "color": COLORS.get(k, "#adb5bd"),
                          # Telecalling's Interested filter also holds Detail Sent; this column doesn't
                          "filter": "interested_only" if k == "interested" else k} for k in order]}
