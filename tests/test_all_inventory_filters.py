"""All Inventory: multi-select filters, the Lot Based Summary filter fix, and
the removal of the Movement table.
"""
import pytest

from routers.devices import _multi, _device_search_filters
from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)


@pytest.mark.parametrize("raw,expected", [
    ("", []), (None, []), ("a", ["a"]), ("a,b", ["a", "b"]),
    (" a , b ,, c ", ["a", "b", "c"]), (["a", "b"], ["a", "b"]),
])
def test_multi_splits_filter_values(raw, expected):
    assert _multi(raw) == expected


def _stage_clauses(fs):
    """Stage clauses only — every search also hides External Partner Test tags
    (2026-11, test-data isolation), which is not what these tests check."""
    return [c for c in fs if "current_stage" in str(c.compile(compile_kwargs={"literal_binds": True}))]


def test_single_value_urls_still_work():
    """People have pasted and bookmarked ?stage=iqc — one value must behave
    exactly as it did before multi-select."""
    one = _stage_clauses(_device_search_filters("", "iqc", "", "", "", "", "", ""))
    assert len(one) == 1


def test_multiple_stages_produce_one_in_clause():
    many = _stage_clauses(_device_search_filters("", "iqc,stock_in,sold", "", "", "", "", "", ""))
    assert len(many) == 1
    assert "IN" in str(many[0].compile(compile_kwargs={"literal_binds": True})).upper()


def test_unknown_stage_value_is_ignored_not_fatal():
    """A stale bookmark naming a stage that no longer exists must not 500."""
    assert _stage_clauses(_device_search_filters("", "not_a_stage", "", "", "", "", "", "")) == []
    mixed = _stage_clauses(_device_search_filters("", "iqc,not_a_stage", "", "", "", "", "", ""))
    assert len(mixed) == 1


def test_exclude_sold_respects_a_multi_selection_containing_sold():
    """Asking for Sold among several stages must not then exclude Sold."""
    f = _stage_clauses(_device_search_filters("", "iqc,sold", "", "", "", "", "", "", exclude_sold=True))
    # Active Stock Only still hides GRN (2026-11), but never Sold once Sold is picked.
    assert not any("NOT IN" in str(c.compile(compile_kwargs={"literal_binds": True})) and "sold" in
                   str(c.compile(compile_kwargs={"literal_binds": True})).split("NOT IN", 1)[1] for c in f), f


def test_lot_summary_takes_the_page_filters():
    import inspect
    from routers import devices

    assert "filters" in inspect.signature(devices._build_lot_summary).parameters
    src = inspect.getsource(devices.device_search)
    assert "_build_lot_summary(db, filters)" in src


def test_page_renders_with_multiselect_and_no_movement(app_client, make_user):  # noqa: F811
    username, password = make_user("inventory_manager")
    _login(app_client, username, password)
    html = app_client.get("/devices", follow_redirects=True).text

    for name in ("stage", "lot", "grade", "device_type", "stock_type", "entity"):
        assert f'id="ms_val_{name}"' in html, f"{name} is not a multi-select"
    assert "ms-opt" in html
    # Movement table is gone, loader and all.
    assert "devicesMovementTable" not in html
    assert "devicesMovementTbody" not in html
    assert "employeeFilterSelect" not in html


def test_filtering_by_two_stages_returns_200(app_client, make_user):  # noqa: F811
    username, password = make_user("inventory_manager")
    _login(app_client, username, password)
    r = app_client.get("/devices?stage=iqc,stock_in&fs=1", follow_redirects=True)
    assert r.status_code == 200, r.text[:1500]
