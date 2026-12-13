"""Table checkboxes look the same on every device (2026-12-13, Pankaj).

Drawn by app.css (appearance: none) so iPhone, iPad, Mac, Windows and
Chromebook show one 18px box: dark border when tickable, blue when ticked,
grey when it can't be ticked. Return Stock rows that can't move show a grey
(disabled) box, and select-all / tag scans skip grey boxes."""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
CSS = (ROOT / "static/css/app.css").read_text(encoding="utf-8")


def test_one_drawn_checkbox_style_for_tables():
    assert "Table checkboxes, one look on every device" in CSS
    rule = CSS.split("Table checkboxes, one look on every device", 1)[1][:4000]
    assert "appearance: none" in rule
    assert "width: 18px" in rule and "#64748b" in rule              # strong border when enabled
    assert ":checked" in rule and ":indeterminate" in rule          # tick and part-ticked dash
    assert ":is(:disabled, [readonly], [aria-disabled=\"true\"])" in rule
    assert "[data-bs-theme=dark]" in rule                           # dark theme too
    assert ":not([role=switch])" in rule                            # switches untouched


def test_old_lighter_row_border_rule_removed():
    assert "table tbody input[type=checkbox].form-check-input:not(:checked) { border-color" not in CSS


def test_return_stock_shows_a_disabled_box_when_the_row_cannot_move():
    t = (ROOT / "templates/lots/stock_in.html").read_text(encoding="utf-8")
    row = t.split("{% if row.can_move_l12 %}", 1)[1][:600]
    assert "{% else %}" in row and 'class="rs-row-check"' in row and "disabled" in row
    assert "chk.remove()" not in t                                  # sold row: greyed, not removed
    assert "chk.disabled = true" in t


def test_select_all_and_scans_skip_disabled_boxes():
    gt = (ROOT / "static/js/global-table.js").read_text(encoding="utf-8")
    assert ".find(saRow).not(':disabled').prop('checked', checked)" in gt
    scan = (ROOT / "static/js/tag-scan-autocheck.js").read_text(encoding="utf-8")
    assert "!cb.disabled" in scan and "chk.disabled" in scan
