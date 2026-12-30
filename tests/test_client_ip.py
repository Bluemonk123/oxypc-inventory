"""Logs keep the visitor's real IP, not the proxy's (2026-12-30, Pankaj)."""
from types import SimpleNamespace as NS

import pytest

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)
from tests.test_rental_doc_numbers import _run
from utils.client_ip import client_ip


@pytest.mark.parametrize("xff,want", [
    ("203.92.39.42", "203.92.39.42"),
    ("8.8.8.8, 203.92.39.42", "203.92.39.42"),               # left part typed by the caller: ignored
    ("203.92.39.42, 10.0.0.5", "203.92.39.42"),              # an inner proxy on the right
    ("10.199.207.22", "10.199.207.22"),                      # office LAN
    ("rubbish, 203.92.39.42", "203.92.39.42"), (None, "172.19.0.1"), ("rubbish", "172.19.0.1")])
def test_client_ip(xff, want):
    assert client_ip(NS(headers={"x-forwarded-for": xff} if xff else {}, client=NS(host="172.19.0.1"))) == want


def test_no_request():
    assert client_ip(None) is None and client_ip(NS(client=NS(host="api_key"))) == "api_key"


def test_login_log_has_the_real_ip(app_client, make_user):  # noqa: F811
    u, p = make_user("admin")
    app_client.headers["x-forwarded-for"] = "1.2.3.4, 203.92.39.42"
    try:
        _login(app_client, u, p)
    finally:
        del app_client.headers["x-forwarded-for"]
    assert _run(f"print((await db.execute(text(\"select l.ip_address from login_logs l join users u on u.id = l.user_id where u.username = '{u}' and l.action = 'login'\"))).scalar())") == "203.92.39.42"
