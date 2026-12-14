"""Roll back after a failed optional section without breaking the page (2026-12-14).

Many pages build an optional dashboard in try/except and roll the session back
when it fails, so the rest of the page still loads. But a rollback expires
every object loaded in that session — including the signed-in user — and the
template then reads current_user.username, which tries to reload it outside
the async context (MissingGreenlet) and turns the page into a 500. Found on
Business P&L for a Financial Year with no months yet.
"""


async def rollback_keep_user(db, user=None):
    await db.rollback()
    if user is not None:
        try:
            await db.refresh(user)
        except Exception:      # not in this session (nothing was expired) — fine
            pass
