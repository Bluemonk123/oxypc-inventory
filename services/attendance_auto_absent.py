"""Automatic Absent (2026-12-02, Pankaj): working hours are 9:00 AM - 6:00 PM
IST. Anyone who has not marked attendance by 6:00 PM is recorded as Absent
for that day — a row with no check-in, status "absent", marked by "system".

- Runs from main.py's startup loop; checks every few minutes and acts once
  the clock is past 6:00 PM (app_now() is IST).
- Today only, never back-fills older days. Sundays are skipped.
- Active users only (status True). A user who already has a row for the day
  (checked in, or marked by an admin) is never touched: INSERT ... ON CONFLICT
  DO NOTHING on uq_attendance_user_date, so a repeat run or a race with a late
  check-in can't create a second row or overwrite one.
"""
import asyncio
import logging
from datetime import date

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from utils.timezone import app_now

AUTO_ABSENT_AFTER_MINUTES = 18 * 60   # 6:00 PM IST — end of working hours
SKIP_WEEKDAYS = {6}                   # Sunday (Mon=0 .. Sun=6)
AUTO_NOTE = "Auto: not marked by 6:00 PM"
_CHECK_EVERY_SECONDS = 300

_log = logging.getLogger(__name__)


async def mark_absent_for(db, day: date) -> int:
    """Insert an Absent row for every active user without a row on `day`.
    Returns how many rows were added."""
    import uuid
    from models.attendance import Attendance
    from models.user import User

    users = (await db.execute(
        select(User.id, User.username, User.full_name).where(User.status.is_(True))
    )).all()
    have = set((await db.execute(
        select(Attendance.user_id).where(Attendance.date == day)
    )).scalars().all())
    rows = [dict(id=uuid.uuid4(), user_id=u.id, username=u.username, full_name=u.full_name,
                 date=day, check_in=None, status="absent", notes=AUTO_NOTE,
                 marked_by="system", created_at=app_now())
            for u in users if u.id not in have]
    if not rows:
        return 0
    res = await db.execute(
        pg_insert(Attendance.__table__).values(rows)
        .on_conflict_do_nothing(index_elements=["user_id", "date"])   # uq_attendance_user_date
    )
    await db.commit()
    return res.rowcount if res.rowcount is not None and res.rowcount >= 0 else len(rows)


async def run_once(now=None) -> int:
    """Mark today's absentees if it is past 6:00 PM on a working day."""
    now = now or app_now()
    if now.weekday() in SKIP_WEEKDAYS:
        return 0
    if now.hour * 60 + now.minute <= AUTO_ABSENT_AFTER_MINUTES:
        return 0
    from database import AsyncSessionLocal
    async with AsyncSessionLocal() as db:
        return await mark_absent_for(db, now.date())


async def scheduler_loop() -> None:
    """Started once from main.py's startup (single worker)."""
    await asyncio.sleep(45)                     # let startup finish first
    done_for = None
    while True:
        try:
            now = app_now()
            if done_for != now.date():
                added = await run_once(now)
                if now.hour * 60 + now.minute > AUTO_ABSENT_AFTER_MINUTES:
                    done_for = now.date()       # one pass per evening
                    if added:
                        _log.info(f"  [AutoAbsent] {now.date()}: {added} marked absent")
        except Exception as exc:                # noqa: BLE001 — retried next check
            _log.warning(f"  [AutoAbsent] error: {exc}")
        await asyncio.sleep(_CHECK_EVERY_SECONDS)
