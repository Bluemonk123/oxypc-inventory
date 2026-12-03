"""Invoice barcode (2026-12-02, Pankaj): the Tax Invoice prints a Code128 of
its Invoice Number beside the billing entity; the top bar search finds that
number (GET /invoices/api/by-number) and lists every tag on the invoice."""
from tests.test_customise_grn import _q
from tests.test_iqc_new_user import _login, make_user  # noqa: F401  (fixture)


def test_invoice_barcode_svg_scales():
    from routers.invoices import invoice_barcode_svg
    svg = invoice_barcode_svg("RC/26-27/CN20")
    assert svg.startswith("<svg") and 'viewBox="0 0 ' in svg and "mm" not in svg
    assert invoice_barcode_svg("") == ""


def test_invoice_lookup_lists_tags(app_client, make_user):  # noqa: F811
    inv = _q("select invoice_no from sales where coalesce(invoice_no,'') <> '' "
             "group by invoice_no having count(*) between 2 and 50 limit 1")
    if not inv or inv == "None":
        return
    n = int(_q(f"select count(*) from sales where upper(trim(invoice_no)) = upper('{inv}')"))
    sid = _q(f"select id from sales where invoice_no = '{inv}' limit 1")
    u, pw = make_user("admin")
    _login(app_client, u, pw)
    d = app_client.get("/invoices/api/by-number", params={"q": inv.lower()}).json()
    assert d["found"] and d["count"] == n and len(d["tags"]) == n
    assert {"barcode", "model", "sale_number", "stage"} <= set(d["tags"][0])
    assert app_client.get("/invoices/api/by-number", params={"q": "NO-SUCH-INV-XYZ"}).json() == {"found": False}
    html = app_client.get(f"/invoices/print/{sid}").text
    head = html.split('class="dochead"', 1)[1].split('class="billto"', 1)[0]
    assert 'class="dh-bc"' in head and "<svg" in head            # barcode right of logo + name
    assert "GSTIN" in head


def test_pan_from_gstin():
    from utils.doc_barcode import pan_from_gstin
    assert pan_from_gstin("06AACCO7680B2ZJ") == "AACCO7680B"
    assert pan_from_gstin(" 06aacco7680b2zj ") == "AACCO7680B"
    assert pan_from_gstin("") == "" and pan_from_gstin("12345") == ""


def test_invoice_lookup_hidden_from_roles_without_sales(app_client, make_user):  # noqa: F811
    inv = _q("select invoice_no from sales where coalesce(invoice_no,'') <> '' limit 1")
    if not inv or inv == "None":
        return
    u, pw = make_user("l1_engineer")
    _login(app_client, u, pw)
    assert app_client.get("/invoices/api/by-number", params={"q": inv}).json() == {"found": False}
