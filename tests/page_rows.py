"""Read a table's rows from a page whose rows are sent as JSON (2026-12-14).

Big queue tables (L1/L2, Parts GRN …) move their <tbody> rows into a
<script type="application/json" id="<table id>Rows"> block since 2026-12-10
(utils/table_rows.rows_as_data). Tests that looked for a row in the HTML use
this instead: each row comes back as (tr attributes, [(td attributes, html)]).
"""
import json
import re


def page_rows(html, table_id):
    m = re.search(r'<script type="application/json" id="%s">(.*?)</script>' % re.escape(table_id + "Rows"), html, re.S)
    if not m:
        return []
    return [(r.get("a", {}), [(a, h) for a, h in r.get("c", [])]) for r in json.loads(m.group(1).replace("<\\/", "</"))]


def row_by_attr(html, table_id, attr, value):
    for a, cells in page_rows(html, table_id):
        if a.get(attr) == value:
            return a, cells
    return None
