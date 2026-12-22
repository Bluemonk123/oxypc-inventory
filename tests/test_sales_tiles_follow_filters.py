"""Sales page tiles (2026-12-22): the filter bar applies to all four tiles."""
from routers.sales import _sales_tile_conds


def test_no_filter_counts_every_tag():
    assert _sales_tile_conds() == ([], False)


def test_tag_filters_narrow_tags_without_needing_a_sale():
    conds, by_sale = _sales_tile_conds(grade="A,B", stock_type="as_is", q="dell")
    assert len(conds) == 3 and by_sale is False


def test_sale_filters_count_only_tags_with_a_matching_sale():
    for kw in ({"date_from": "2026-12-01"}, {"sold_by_filter": "ravi"}, {"sale_type": "replaced"},
               {"invoice": "INV-1"}, {"customer": "x"}):
        conds, by_sale = _sales_tile_conds(grade="A", **kw)
        assert by_sale is True and len(conds) == 1
        sql = str(conds[0])
        assert "FROM sales JOIN devices" in sql and "devices.grade IN" in sql      # not tied to the outer query
