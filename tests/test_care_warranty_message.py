"""Care agent: plain warranty wording (2026-12-13, Pankaj).

routers/care_api.warranty_message gives the agent one sentence: active until
DD-MM-YYYY (N days left); ended (a ticket can still be raised); being set up
(paired within the last 7 days); or not found (raise a "Warranty question")."""
from datetime import timedelta
from types import SimpleNamespace

from routers.care_api import warranty_message
from utils.timezone import app_now


def test_active_shows_date_and_days_left():
    exp = app_now() + timedelta(days=40)
    msg = warranty_message({"status": "active", "days_left": 40, "expiry_date": exp}, SimpleNamespace(paired_at=None))
    assert msg == f"Your warranty is active until {exp.strftime('%d-%m-%Y')} (40 days left)."


def test_expired_still_invites_a_ticket():
    msg = warranty_message({"status": "expired"}, SimpleNamespace(paired_at=None))
    assert "has ended" in msg and "raise a ticket" in msg


def test_recently_paired_is_being_set_up():
    p = SimpleNamespace(paired_at=app_now() - timedelta(days=2))
    assert "being set up" in warranty_message({"status": "not_found"}, p)


def test_older_pairing_without_warranty_asks_for_a_warranty_question():
    p = SimpleNamespace(paired_at=app_now() - timedelta(days=30))
    msg = warranty_message({"status": "not_found"}, p)
    assert "couldn't find" in msg and "Warranty question" in msg
