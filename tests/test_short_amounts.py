"""Short amounts on screen (2026-12-06, Pankaj): above 99,999 -> NN.NN Lk /
Cr / Ar, full figure kept as the element's text; documents keep | inr."""
import pathlib

from utils.amounts import amt, amt_text, inr

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_short_text_rules():
    assert amt_text(99999) == "99,999"
    assert amt_text(100000) == "1.00 Lk"
    assert amt_text(123456) == "1.23 Lk"
    assert amt_text(9999999) == "1.00 Cr"          # 99.99999 Lk rounds up a unit
    assert amt_text(12345678) == "1.23 Cr"
    assert amt_text(1234567890) == "1.23 Ar"
    assert amt_text(-250000) == "-2.50 Lk"
    assert amt_text(None) == "0"


def test_amt_keeps_full_figure_for_exports():
    html = str(amt(123456))
    assert 'data-s="1.23 Lk"' in html and ">1,23,456<" in html and 'class="oxy-amt-f"' in html
    assert str(amt(950)) == "950"
    assert inr(123456) == "1,23,456"


def test_documents_keep_full_values():
    for doc in ("invoices/print.html", "dealers/quotation_print.html", "crm/quotes/print.html",
                "rentals/print.html", "dealers/order_invoice.html"):
        src = (ROOT / "templates" / doc).read_text(encoding="utf-8")
        assert "| amt" not in src and "|amt" not in src, doc


def test_browser_helper_loaded_in_head():
    base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
    assert base.index("/static/js/amounts.js") < base.index("</head>")
    js = (ROOT / "static" / "js" / "amounts.js").read_text(encoding="utf-8")
    assert "window.oxyAmt" in js and "window.oxyAmtHtml" in js and "'Ar'" in js
    css = (ROOT / "static" / "css" / "app.css").read_text(encoding="utf-8")
    assert ".oxy-amt::after { content: attr(data-s); }" in css


def test_page_exports_respect_pricing_export():
    """Page-built Excel/CSV (2026-12-06): pages set price_module, base.html
    turns it into window.OXY_PRICE_EXPORT, date-export.js drops price columns."""
    base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
    assert "can(current_user, price_module, 'pricing_export')" in base
    js = (ROOT / "static" / "js" / "date-export.js").read_text(encoding="utf-8")
    assert "window.OXY_PRICE_EXPORT === false && isPriceHdr(h)" in js
    for t in ("iqc/list", "sales/ready_list", "lots/grn_register", "lots/detail", "spare_parts/list",
              "rentals/list", "grn/post_iqc", "product_master/pricing_calculator"):
        assert "{% set price_module" in (ROOT / "templates" / f"{t}.html").read_text(encoding="utf-8"), t
