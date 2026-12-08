"""Set own password after an admin reset (2026-11-29, Data Security Checklist D2).

When an admin resets a user's password, the user must choose their own new
password at their next login before they can use any page. Stored as an
app_settings row "pwreset:<user id>" (no schema change); removed once the user
has set their password. Triggered by an ADMIN RESET and, since 2026-12-08,
by creating a NEW staff account (value "new"), so a new user sets their own
password at first login.
"""
PREFIX = "pwreset:"
SET_PAGE = "/auth/set-password"
ALLOWED_PATHS = (SET_PAGE, "/auth/logout")


def _key(user_id) -> str:
    return (PREFIX + str(user_id))[:50]


async def mark(db, user_id, by: str = None, reason: str = "reset") -> None:
    """reason: "reset" (admin reset) or "new" (new account, first login)."""
    from models.settings import AppSetting
    val = "new" if reason == "new" else "1"
    desc = ("Must set own password at first login (new account)" if val == "new"
            else "Must set own password at next login (admin reset)")
    row = await db.get(AppSetting, _key(user_id))
    if row is None:
        db.add(AppSetting(key=_key(user_id), value=val, updated_by=(by or "")[:50], description=desc))
    else:
        row.value, row.updated_by, row.description = val, (by or "")[:50], desc


async def is_pending(db, user_id) -> bool:
    from models.settings import AppSetting
    return (await db.get(AppSetting, _key(user_id))) is not None


async def reason(db, user_id) -> str:
    """"new" for a new account, "reset" for an admin reset, "" if nothing pending."""
    from models.settings import AppSetting
    row = await db.get(AppSetting, _key(user_id))
    if row is None:
        return ""
    return "new" if row.value == "new" else "reset"


async def clear(db, user_id) -> None:
    from models.settings import AppSetting
    row = await db.get(AppSetting, _key(user_id))
    if row is not None:
        await db.delete(row)
