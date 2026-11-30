"""Set own password after an admin reset (2026-11-29, Data Security Checklist D2).

When an admin resets a user's password, the user must choose their own new
password at their next login before they can use any page. Stored as an
app_settings row "pwreset:<user id>" (no schema change); removed once the user
has set their password. Only an ADMIN RESET triggers this.
"""
PREFIX = "pwreset:"
SET_PAGE = "/auth/set-password"
ALLOWED_PATHS = (SET_PAGE, "/auth/logout")


def _key(user_id) -> str:
    return (PREFIX + str(user_id))[:50]


async def mark(db, user_id, by: str = None) -> None:
    from models.settings import AppSetting
    row = await db.get(AppSetting, _key(user_id))
    if row is None:
        db.add(AppSetting(key=_key(user_id), value="1", updated_by=(by or "")[:50],
                          description="Must set own password at next login (admin reset)"))
    else:
        row.value, row.updated_by = "1", (by or "")[:50]


async def is_pending(db, user_id) -> bool:
    from models.settings import AppSetting
    return (await db.get(AppSetting, _key(user_id))) is not None


async def clear(db, user_id) -> None:
    from models.settings import AppSetting
    row = await db.get(AppSetting, _key(user_id))
    if row is not None:
        await db.delete(row)
