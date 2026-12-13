"""All Inventories › Models: Card | Table share one header (2026-12-13, Pankaj).

The Table view header matches the Card view: title "Models", tags count in
the pale badge, Open / Blocked checkboxes, Sort (Most in stock, Most grade A,
A–Z), Reset and Export. Entity / Device Type / Make / Touch / Stock /
Location are left to the page filters (kept hidden — msParams reads them)."""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
T = (ROOT / "templates/devices/list.html").read_text(encoding="utf-8")


def _header():
    i = T.index('<div class="card-header bg-white py-2" data-hdr-keep>')
    return T[i:T.index('<ul class="nav nav-pills ms-gtabs', i)]


def test_title_is_models_not_model_table():
    h = _header()
    assert ">Models</strong>" in h and "Model Table" not in h


def test_open_blocked_and_sort_like_the_cards():
    h = _header()
    assert 'id="msAvOpen"' in h and 'id="msAvBlocked"' in h and 'id="ms_val_s_avail"' in h
    for key in ("stock", "a", "az"):
        assert f'data-sort="{key}"' in h
    assert "multiselect_inline('s_avail'" not in h                  # the old Availability dropdown is gone


def test_page_filter_dropdowns_kept_hidden():
    h = _header()
    hidden = h.split('<div class="d-none" data-no-sheet>', 1)[1].split("</div>", 1)[0]
    for name in ("s_entity", "s_device_type", "s_make", "s_touch", "s_stock", "s_loc"):
        assert f"'{name}'" in hidden


def test_count_badge_counts_tags_and_reset_puts_everything_back():
    js = T[T.index("var dtModel = initGlobalTable('#modelSummaryTable'"):]
    assert "infoCallback" in js and "n += r.total || 0" in js and 'title="Tags"' in js
    assert "msSort('stock')" in js and "$('#msAvOpen, #msAvBlocked').prop('checked', true)" in js
    assert "{ loadingRows: true }" in js                             # shimmer rows until the fetch fills it
