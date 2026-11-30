"""Security alerts to admins (Data Security Checklist E9, 2026-11-29).

In-app bell notifications (type "alert") to every active admin — no email or
SMS needed. Each alert kind is sent at most once per hour (app_settings row
"secalert:<key>" holds the last time), so a burst never floods the bell.

Raised for:
  * failed-login spike — 20+ failed logins (any users) within 15 minutes
  * account locked     — one user hit the failed-login lockout
  * large export       — an All Inventory export of 2,000+ tags
"""
import logging
import time

log = logging.getLogger("oxypc.security")

SPIKE_FAILS, SPIKE_MINUTES = 20, 15
LARGE_EXPORT_ROWS = 2000
_DEDUP_SECONDS = 3600


async def alert_admins(db, key: str, title: str, message: str) -> bool:
    """Notify all active admins unless this key fired within the hour.
    Never raises — an alert must not break the request that triggered it."""
    try:
        from sqlalchemy import select
        from models.notification import Notification
        from models.settings import AppSetting
        from models.user import User, UserRole
        k = ("secalert:" + key)[:50]
        row = await db.get(AppSetting, k)
        now = int(time.time())
        if row and row.value and row.value.isdigit() and now - int(row.value) < _DEDUP_SECONDS:
            return False
        if row is None:
            db.add(AppSetting(key=k, value=str(now), description="Last security alert of this kind"))
        else:
            row.value = str(now)
        admins = (await db.execute(select(User.id).where(User.role == UserRole.admin, User.status == True))).scalars().all()  # noqa: E712
        for uid in admins:
            db.add(Notification(user_id=uid, title=title[:255], message=message, notification_type="alert"))
        await db.commit()
        log.warning("[Security alert] %s — %s", title, message)
        return True
    except Exception as exc:   # noqa: BLE001
        log.warning("[Security alert] could not send %s: %s", key, exc)
        try:
            await db.rollback()
        except Exception:
            pass
        return False


async def check_failed_login_spike(db) -> None:
    from datetime import timedelta
    from sqlalchemy import select, func
    from models.user import LoginLog
    from utils.timezone import app_now
    cutoff = app_now() - timedelta(minutes=SPIKE_MINUTES)
    n = (await db.execute(select(func.count(LoginLog.id)).where(
        LoginLog.action.in_(("login_failed", "mfa_failed")), LoginLog.timestamp >= cutoff))).scalar() or 0
    if n >= SPIKE_FAILS:
        await alert_admins(db, "login-spike", "Many failed logins",
                           f"{n} failed sign-ins in the last {SPIKE_MINUTES} minutes. Check Admin → Login Logs "
                           f"for the accounts and IP addresses involved.")


async def account_locked(db, username: str, ip: str) -> None:
    await alert_admins(db, f"lock:{username}", f"Account locked: {username}",
                       f"{username} was locked after too many failed sign-ins (last attempt from {ip}).")


async def large_export(db, username: str, what: str, rows: int) -> None:
    if rows >= LARGE_EXPORT_ROWS:
        await alert_admins(db, f"export:{username}", f"Large export by {username}",
                           f"{username} downloaded {what} with {rows:,} rows.")
