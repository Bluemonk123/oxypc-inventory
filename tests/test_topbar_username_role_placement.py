"""Topbar (templates/base.html) username/role block, 2026-09-03:
 - Moved to after the Logout button (was between the server-status badge
   and the notification bell).
 - Role badge now sits below the username (stacked in a flex-column),
   not beside it inline.
 - Username rendered uppercase via Bootstrap's text-uppercase utility
   (CSS text-transform, not a Python .upper() call — current_user.full_name
   itself is untouched, so anything reading it elsewhere still gets the
   original casing).
 - Username at 1rem font-size, and the whole stacked block padded 1rem
   left/right (Bootstrap's px-3 utility).
"""
from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)


def test_profile_and_logout_sit_in_the_user_menu(app_client, make_user):  # noqa: F811
    """Since 2026-10-19 the name opens a menu with My Profile and Logout (Logout
    moved there from its own header button); Password joined it 2026-11-08."""
    username, password = make_user("admin")
    _login(app_client, username, password)
    html = app_client.get("/dashboard", follow_redirects=True).text
    menu = html.split('aria-labelledby="userMenuToggle"', 1)[1].split("</ul>", 1)[0]
    assert 'href="/auth/profile"' in menu and 'action="/auth/logout"' in menu
    assert menu.index('href="/auth/profile"') < menu.index('action="/auth/logout"')


def test_username_is_stacked_above_role_and_uppercased(app_client, make_user):  # noqa: F811
    username, password = make_user("admin")
    _login(app_client, username, password)
    html = app_client.get("/dashboard", follow_redirects=True).text
    toggle = html.split('id="userMenuToggle"', 1)[1].split("</a>", 1)[0]
    assert "d-flex flex-column" in toggle and "text-uppercase" in toggle
    # name first, role (plain coloured text since 2026-10-27) below it
    assert toggle.index("text-uppercase") < toggle.index("text-primary fw-semibold")
