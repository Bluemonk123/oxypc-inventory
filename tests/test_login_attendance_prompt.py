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
    # Before the cutoff and not checked in: show it.
    _at(monkeypatch, 9, 30)
    assert app_client.get("/attendance/prompt-status").json() == {"show": True}
    # Choosing In-Office checks in and stays on the page the user landed on.
    csrf = app_client.cookies.get("csrf_token") or "dummy"
    r = app_client.post("/attendance/checkin", data={"csrf_token": csrf, "mode": "in_office", "next": "/dashboard"},
                        follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/dashboard"
    # Already checked in: never again today.
    assert app_client.get("/attendance/prompt-status").json() == {"show": False}


def test_no_prompt_after_cutoff(app_client, make_user, monkeypatch):  # noqa: F811
    user, pw = make_user("sales")
    _login(app_client, user, pw)
    _at(monkeypatch, 14, 0)
    assert app_client.get("/attendance/prompt-status").json() == {"show": True}    # 2:00 PM still counts
    _at(monkeypatch, 14, 1)
    assert app_client.get("/attendance/prompt-status").json() == {"show": False}   # after it: nothing
    _at(monkeypatch, 18, 0)
    assert app_client.get("/attendance/prompt-status").json() == {"show": False}


def test_no_prompt_before_6am(app_client, make_user, monkeypatch):  # noqa: F811
    user, pw = make_user("sales")
    _login(app_client, user, pw)
    _at(monkeypatch, 2, 0)
    assert app_client.get("/attendance/prompt-status").json() == {"show": False}   # night login: nothing
    _at(monkeypatch, 5, 59)
    assert app_client.get("/attendance/prompt-status").json() == {"show": False}
    _at(monkeypatch, 6, 0)
    assert app_client.get("/attendance/prompt-status").json() == {"show": True}    # from 6:00 AM


def test_no_modal_without_login_flag(app_client, make_user):  # noqa: F811
    user, pw = make_user("sales")
    _login(app_client, user, pw)
    app_client.cookies.delete("att_prompt")
    assert 'id="attPromptModal"' not in app_client.get("/attendance").text


def test_next_only_same_site():
    assert att._safe_next("/devices?x=1") == "/devices?x=1"
    for bad in ("https://evil.example/", "//evil.example", "/\\evil", "", "javascript:alert(1)"):
        assert att._safe_next(bad) == ""


def test_my_attendance_modal_renamed(app_client, make_user):  # noqa: F811
    user, pw = make_user("sales")
    _login(app_client, user, pw)
    html = app_client.get("/attendance").text
    assert "Submit Your Attendance</h5>" in html
    assert "</i>Check In</h5>" not in html
