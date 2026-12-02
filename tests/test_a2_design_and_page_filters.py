"""A2 design (2026-12-02, Pankaj) + filters on Product Return, Parts
Dashboard and Activity Board."""
import re

from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)


def test_theme_loaded_after_app_css(app_client, make_user):  # noqa: F811
    user, pw = make_user("admin")
    _login(app_client, user, pw)
    html = app_client.get("/attendance").text
    a, d, t = html.index("/static/css/app.css"), html.index("/static/css/dash.css"), html.index("/static/css/theme-a2.css")
    assert a < d < t
    css = app_client.get("/static/css/theme-a2.css").text
    # colours are light-mode only, so dark mode keeps its own look
    assert ":root:not([data-bs-theme=dark]) #sidebar" in css
    assert "#tbSearchWrap" in css and ".pipeline-row .pipeline-strip::after" in css


def test_kpi_tiles_are_dark():
    from services import dash_widgets as dw
    for style in ("gradient", "spark", "card"):
        k = dw.kpi("X", "1", "d", True, "teal", style=style)
        assert k["bg"].startswith("linear-gradient(135deg, color-mix(") and k["fg"] == "#ffffff"


def test_view_data_switch_moves_to_top_bar_script(app_client, make_user):  # noqa: F811
    user, pw = make_user("admin")
    _login(app_client, user, pw)
    html = app_client.get("/returns").text
    assert "document.querySelector('.dash-hero [data-dash-toggle]')" in html
    assert "data-dash-toggle" in html


def test_returns_filters(app_client, make_user):  # noqa: F811
    user, pw = make_user("admin")
    _login(app_client, user, pw)
    html = app_client.get("/returns").text
    assert 'id="retFilters"' in html
    for name in ("entity", "device_type", "brand", "return_type", "date_from", "date_to"):
        assert f'name="{name}"' in html
    all_rows = app_client.get("/returns").text.count("<tr")
    none = app_client.get("/returns?date_from=2099-01-01&date_to=2099-01-02").text
    assert none.count("<tr") <= all_rows
    r = app_client.get("/returns?entity=Nobody+Entity&return_type=dealer&brand=zz&device_type=Laptop")
    assert r.status_code == 200 and 'value="dealer" selected' in r.text


def test_parts_dashboard_filters(app_client, make_user):  # noqa: F811
    user, pw = make_user("admin")
    _login(app_client, user, pw)
    html = app_client.get("/parts-dashboard").text
    assert 'id="pdFilters"' in html
    def part_numbers(h):
        m = re.search(r'Part numbers</span>\s*<span class="dash-kpi-v">([^<]+)<', h)
        return int(m.group(1).replace(",", "")) if m else None
    full = part_numbers(html)
    none = part_numbers(app_client.get("/parts-dashboard?category=__no_such_category__").text)
    assert none == 0 and (full is None or full >= 0)
    r = app_client.get("/parts-dashboard?source=harvest&date_from=2026-06-01&date_to=2026-12-01")
    assert r.status_code == 200 and 'value="harvest" selected' in r.text


def test_range_week_buckets():
    from datetime import date
    from routers.part_sales import _range_week_buckets
    labels, bounds = _range_week_buckets(date(2026, 11, 3), date(2026, 11, 30))
    assert len(labels) == len(bounds) == 5 and bounds[0][0].weekday() == 0
    labels, _b = _range_week_buckets(date(2025, 1, 1), date(2026, 11, 30))
    assert len(labels) == 26                                 # capped


def test_activity_board_filters(app_client, make_user):  # noqa: F811
    user, pw = make_user("admin")
    _login(app_client, user, pw)
    html = app_client.get("/activity-board").text
    assert 'id="abFilters"' in html and 'name="cards"' in html
    only = app_client.get("/activity-board?cards=accounts&date_from=2026-11-01")
    assert only.status_code == 200
    assert 'value="2026-11-01"' in only.text


def test_dashboard_pipeline_ready_label():
    """The pipeline's Ready to Sale stage is labelled "Ready" (A2)."""
    import pathlib
    t = (pathlib.Path(__file__).resolve().parent.parent / "templates" / "dashboard.html").read_text()
    assert "('ready_to_sale', 'Ready'," in t and "'Ready to Sale', 'success'" not in t
    assert "variant='tint', title=label" in t        # category tiles are tint tiles
