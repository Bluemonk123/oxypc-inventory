"""Login attendance prompt (2026-12-02, Pankaj): right after login the first
page asks "Submit Your Attendance" (In-Office / Work From Home) once, only
before the 2:00 PM cutoff and only when the user has not checked in today.
The My Attendance modal is renamed from "Check In" to the same title."""
from datetime import datetime

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)

import routers.attendance as att


def _at(monkeypatch, h, m=0):
    monkeypatch.setattr(att, "app_now", lambda: datetime.now().replace(hour=h, minute=m, second=0, microsecond=0))


def test_prompt_after_login_then_checkin(app_client, make_user, monkeypatch):  # noqa: F811
    user, pw = make_user("sales")
    _login(app_client, user, pw)
    # Login leaves the one-time flag; the first page carries the modal.
    assert app_client.cookies.get("att_prompt") == "1"
    html = app_client.get("/attendance").text
    assert 'id="attPromptModal"' in html and "Submit Your Attendance" in html
    assert 'class="att-greet' in html and "data-att-line" in html   # greeting + motivating line
    # Before the cutoff and not checked in: show it.
    _at(monkeypatch, 9, 30)
    assert app_client.get("/attendance/prompt-status").json() == {"show": True, "after_hours": False}
    # Choosing In-Office checks in and stays on the page the user landed on.
    csrf = app_client.cookies.get("csrf_token") or "dummy"
    r = app_client.post("/attendance/checkin", data={"csrf_token": csrf, "mode": "in_office", "next": "/dashboard"},
                        follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/dashboard"
    # Already checked in: never again today.
    assert app_client.get("/attendance/prompt-status").json()["show"] is False


def test_prompt_after_6pm_still_blocks(app_client, make_user, monkeypatch):  # noqa: F811
    """After 6:00 PM the window still blocks the app until the user submits;
    it says the day is recorded as Absent, and the check-in records Absent."""
    user, pw = make_user("sales")
    _login(app_client, user, pw)
    _at(monkeypatch, 17, 59)
    assert app_client.get("/attendance/prompt-status").json() == {"show": True, "after_hours": False}
    _at(monkeypatch, 18, 1)
    assert app_client.get("/attendance/prompt-status").json() == {"show": True, "after_hours": True}
    assert "data-att-after-hours" in app_client.get("/attendance").text
    _at(monkeypatch, 23, 59)
    assert app_client.get("/attendance/prompt-status").json()["show"] is True
    csrf = app_client.cookies.get("csrf_token") or "dummy"
    app_client.post("/attendance/checkin", data={"csrf_token": csrf, "mode": "in_office", "next": "/attendance"},
                    follow_redirects=False)
    assert app_client.get("/attendance/prompt-status").json()["show"] is False   # submitted: app opens


def test_submitted_rules():
    from types import SimpleNamespace as R
    assert att._attendance_submitted(None) is False
    assert att._attendance_submitted(R(check_in=datetime(2026, 12, 2, 9, 0), marked_by=None)) is True
    assert att._attendance_submitted(R(check_in=None, marked_by="admin1")) is True      # admin marked the day
    assert att._attendance_submitted(R(check_in=None, marked_by="system")) is False     # auto Absent: still ask


def test_no_prompt_before_6am(app_client, make_user, monkeypatch):  # noqa: F811
    user, pw = make_user("sales")
    _login(app_client, user, pw)
    _at(monkeypatch, 2, 0)
    assert app_client.get("/attendance/prompt-status").json() == {"show": False}   # night login: nothing
    _at(monkeypatch, 5, 59)
    assert app_client.get("/attendance/prompt-status").json() == {"show": False}
    _at(monkeypatch, 6, 0)
    assert app_client.get("/attendance/prompt-status").json()["show"] is True      # from 6:00 AM


def test_modal_without_login_flag(app_client, make_user):  # noqa: F811
    """2026-12-09: a session carried over from yesterday (no att_prompt cookie)
    must still be asked; the server's prompt-status decides."""
    user, pw = make_user("sales")
    _login(app_client, user, pw)
    app_client.cookies.delete("att_prompt")
    assert 'id="attPromptModal"' in app_client.get("/attendance").text


def test_next_only_same_site():
    assert att._safe_next("/devices?x=1") == "/devices?x=1"
    for bad in ("https://evil.example/", "//evil.example", "/\\evil", "", "javascript:alert(1)"):
        assert att._safe_next(bad) == ""


def test_my_attendance_modal_renamed(app_client, make_user):  # noqa: F811
    user, pw = make_user("sales")
    _login(app_client, user, pw)
    html = app_client.get("/attendance").text
    assert "Submit Your Attendance</h5>" in html
    assert 'class="att-greet' in html                                 # same greeting on My Attendance
    assert "</i>Check In</h5>" not in html


def test_simple_status_rules():
    """Working hours 9:00 AM - 6:00 PM: up to 1:00 PM present / wfh, after
    1:00 PM half day, after 6:00 PM absent; "late" is never set."""
    def st(h, m, mode="in_office"):
        return att._checkin_status(datetime(2026, 12, 2, h, m), mode)
    assert st(8, 30) == "present" and st(9, 0) == "present" and st(11, 45) == "present"
    assert st(13, 0) == "present" and st(13, 0, "wfh") == "wfh"
    assert st(13, 1) == "half_day" and st(13, 1, "wfh") == "half_day" and st(17, 59) == "half_day"
    assert st(18, 0) == "half_day" and st(18, 1) == "absent" and st(22, 0, "wfh") == "absent"
    assert "late" not in {st(h, m) for h in range(6, 23) for m in (0, 30)}


def test_auto_absent_rules():
    """No DB work before 6:00 PM or on a Sunday."""
    import asyncio
    from services import attendance_auto_absent as aa
    assert asyncio.run(aa.run_once(datetime(2026, 12, 2, 17, 59))) == 0   # Wednesday, before 6 PM
    assert asyncio.run(aa.run_once(datetime(2026, 12, 2, 18, 0))) == 0    # 6:00 PM itself: not yet
    assert asyncio.run(aa.run_once(datetime(2026, 12, 6, 19, 0))) == 0    # Sunday: skipped


def test_auto_absent_marks_only_unmarked(make_user):  # noqa: F811
    """After 6:00 PM every active user with no row that day gets Absent; a
    user who checked in is untouched; inactive users are skipped; a second
    run adds nothing."""
    import pathlib
    from tests.test_sale_company_resolution import _run
    root = str(pathlib.Path(__file__).resolve().parent.parent)
    a, _ = make_user("sales")
    b, _ = make_user("sales")
    out = _run(f"""
import asyncio, sys
from datetime import date, datetime
sys.path.insert(0, r"{root}")
import models  # noqa
from sqlalchemy import select, delete, update
from database import AsyncSessionLocal
from models.user import User
from models.attendance import Attendance
from services.attendance_auto_absent import mark_absent_for, AUTO_NOTE
DAY = date(2099, 1, 7)
async def main():
    async with AsyncSessionLocal() as db:
        await db.execute(delete(Attendance).where(Attendance.date == DAY))
        ua = (await db.execute(select(User).where(User.username == "{a}"))).scalar_one()
        ub = (await db.execute(select(User).where(User.username == "{b}"))).scalar_one()
        db.add(Attendance(user_id=ua.id, username=ua.username, date=DAY, check_in=datetime(2099, 1, 7, 9, 5), status="present"))
        await db.execute(update(User).where(User.id == ub.id).values(status=False))
        await db.commit()
        n1 = await mark_absent_for(db, DAY)
        n2 = await mark_absent_for(db, DAY)
        rows = {{r.username: r for r in (await db.execute(select(Attendance).where(Attendance.date == DAY))).scalars()}}
        active = (await db.execute(select(User.username).where(User.status.is_(True)))).scalars().all()
        print("A", rows["{a}"].status, rows["{a}"].check_in is not None)
        print("B", "{b}" in rows)
        others = [rows[u] for u in active if u != "{a}"]
        print("OTHERS", all(r.status == "absent" and r.check_in is None and r.marked_by == "system" and r.notes == AUTO_NOTE for r in others), len(others) == n1)
        print("SECOND", n2)
        await db.execute(delete(Attendance).where(Attendance.date == DAY))
        await db.execute(update(User).where(User.id == ub.id).values(status=True))
        await db.commit()
asyncio.run(main())
""")
    lines = dict(ln.split(" ", 1) for ln in out.strip().splitlines() if " " in ln)
    assert lines["A"] == "present True"          # checked in: untouched
    assert lines["B"] == "False"                 # inactive: skipped
    assert lines["OTHERS"] == "True True"        # everyone else: auto Absent
    assert lines["SECOND"] == "0"                # repeat run adds nothing


def test_late_status_removed(app_client, make_user):  # noqa: F811
    user, pw = make_user("admin")
    _login(app_client, user, pw)
    html = app_client.get("/attendance/report").text
    assert "Late:" not in html and 'value="late"' not in html


def test_login_prompt_is_mandatory(app_client, make_user):  # noqa: F811
    """Can't be dismissed: static backdrop, no Esc, no close (X); the only
    other way out is Cancel & Log out, which clears the login flag."""
    user, pw = make_user("sales")
    _login(app_client, user, pw)
    html = app_client.get("/attendance").text
    i = html.index('id="attPromptModal"'); block = html[i:html.index("/attendance/prompt-status", i)]
    assert 'data-bs-backdrop="static"' in block and 'data-bs-keyboard="false"' in block
    # the X in the header is the logout: a btn-close submit inside the /auth/logout form
    k = block.index('action="/auth/logout"')
    assert 'class="btn-close"' in block[k:k + 400] and "Cancel &amp; Log out" not in block
    assert 'data-bs-dismiss="modal"' not in block
    assert "max-age=0" not in block                     # flag is not cleared on page load any more
    csrf = app_client.cookies.get("csrf_token") or "dummy"
    r = app_client.post("/auth/logout", data={"csrf_token": csrf}, follow_redirects=False)
    assert r.status_code == 303 and "att_prompt=" in r.headers.get("set-cookie", "")
