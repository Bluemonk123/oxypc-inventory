"""Installed app and Assistant timing (2026-12-12/13, Pankaj).

* /app-installed remembers that a user's installed iPhone app was opened, so
  Safari stops offering "Install App" to that user (the route is not gated in
  auth/route_actions.py — every signed-in user may mark their own app).
* Assistant questions record how long each answer took (assistant_queries.answer_ms),
  shown as "Average answer time" and "Slow answers" on the Learning page."""
import inspect
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_app_installed_routes_exist_and_are_mapped():
    from routers import pwa
    paths = {(m, r.path) for r in pwa.router.routes for m in getattr(r, "methods", ())}
    assert ("GET", "/app-installed") in paths and ("POST", "/app-installed") in paths
    from auth.route_actions import ROUTE_ACTIONS
    assert ("POST", "/app-installed") in ROUTE_ACTIONS and ROUTE_ACTIONS[("POST", "/app-installed")] is None


def test_app_key_is_per_user():
    from routers.pwa import _app_key
    assert _app_key("alice") != _app_key("bob") and _app_key("alice").startswith("pwa_app:")


def test_answer_time_is_stored():
    from models.assistant_learning import AssistantQuery
    assert "answer_ms" in AssistantQuery.__table__.columns
    from services.assistant_learn import log_query
    assert "answer_ms" in inspect.signature(log_query).parameters
    page = (ROOT / "templates/assistant/learning.html").read_text(encoding="utf-8")
    assert "Average answer time" in page and "Slow answers" in page
