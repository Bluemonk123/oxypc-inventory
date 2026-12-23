"""/sales Link Sales Person with ticked rows (2026-12-23): only those sales are listed and changed."""
import uuid

from fastapi.routing import APIRoute

from auth.route_actions import ROUTE_ACTIONS
from routers.sales import router, _sale_ids

PATHS = ("/sales/sales-person-links/selected", "/sales/sales-person-links/selected/save")


def test_routes_exist_and_need_sales_edit():
    have = {(m, r.path) for r in router.routes if isinstance(r, APIRoute) for m in r.methods}
    for p in PATHS:
        assert ("POST", p) in have
        assert ROUTE_ACTIONS[("POST", p)] == ("sales_list", "edit")


def test_ids_skip_junk_and_repeats():
    a = uuid.uuid4()
    assert _sale_ids([str(a), "x", "", f" {a} "]) == [a]


def test_faulty_tab_sits_next_to_part_requests():
    html = open("templates/spare_parts/list.html", encoding="utf-8").read()
    order = [html.index(f'id="{t}"') for t in ("requests-tab", "faulty-tab", "psiqc-req-tab", "parts-consumption-tab")]
    assert order == sorted(order)
