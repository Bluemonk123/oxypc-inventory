"""/sales columns (2026-12-23): Sales Person and Customer sit after Date; header, cells and sorting agree."""
import re


def _headers():
    s = open("templates/sales/list.html", encoding="utf-8").read()
    head = s[s.index('<table id="salesTable"'):]
    head = head[:head.index("</thead>")]
    return re.findall(r"<th>([^<]+)</th>", head)


def test_header_order():
    assert _headers() == ["Sale#", "Invoice", "Date", "Sales Person", "Customer", "Tag Number", "Brand/Model", "Lot", "Grade",
                          "Stock Type", "Cost/Unit", "Price", "Margin", "Payment", "By", "Download", "Action"]


def test_sorting_uses_the_same_positions():
    src = open("routers/sales.py", encoding="utf-8").read()
    pos = {h: i for i, h in enumerate(_headers(), 1)}
    for name, col in (("Date", "Sale.sold_at"), ("Sales Person", "Sale.sales_person"), ("Customer", "Sale.customer_name"),
                      ("Tag Number", "Device.barcode"), ("Grade", "Device.grade"), ("Price", "Sale.sale_price"),
                      ("Payment", "Sale.payment_mode"), ("By", "Sale.sold_by")):
        assert f"{pos[name]}: {col}" in src, name
