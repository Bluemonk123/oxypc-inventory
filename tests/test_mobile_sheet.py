"""Phone bottom sheet for dropdowns and dates (static/js/mobile-sheet.js, 2026-12-05)."""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_loaded_after_filter_fields_in_base():
    base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
    ff = base.index("/static/js/filter-fields.js")
    ms = base.index("/static/js/mobile-sheet.js")
    assert ff < ms


def test_filter_fields_hands_date_boxes_to_the_sheet():
    js = (ROOT / "static" / "js" / "filter-fields.js").read_text(encoding="utf-8")
    assert "wrap._dr = { from: from, to: to }" in js
    assert "wrap._dr = { single: inp }" in js
    assert js.count("window.oxsActive && window.oxsActive()") >= 2


def test_sheet_is_phone_only_and_has_apply_reset_close():
    js = (ROOT / "static" / "js" / "mobile-sheet.js").read_text(encoding="utf-8")
    assert "max-width: 1179.98px" in js   # mobile view up to 1179px (2026-12-07)
    for cls in ("oxs-apply", "oxs-reset", "oxs-close", "oxs-search"):
        assert cls in js
    css = (ROOT / "static" / "css" / "app.css").read_text(encoding="utf-8")
    assert "max-height: calc(var(--full-vh, 100vh) * .8)" in css


def test_phone_filter_bar_folds_into_all_filters_panel():
    js = (ROOT / "static" / "js" / "mobile-sheet.js").read_text(encoding="utf-8")
    assert "function filterPanel(bar, opts)" in js and "'All Filters'" in js
    # card headers on phones / tablets (option C, 2026-12-06): roles tagged,
    # Filters button for the header's own filters, "⋯" for extra buttons
    assert "function mhHeader(h)" in js and "mh-fbtn" in js and "function menuSheet(c)" in js
    # button order + Reset only when a header filter is applied (2026-12-06)
    assert "function mhKind(b)" in js and "function mhOver(h)" in js and "mh-rs-off" in js
    assert "Filters Applied" in js
    css = (ROOT / "static" / "css" / "app.css").read_text(encoding="utf-8")
    assert ".filter-bar.oxf .filter-bar-row { display: none !important; }" in css
