"""Big server-rendered tables, sent light (2026-12-10 speed-up).

slim(resp)                 drop template indentation / blank lines from a page
                           (text inside <textarea> / <pre> is left alone).
rows_as_data(resp, table)  move a table's <tbody> rows into one JSON block
                           <script type="application/json" id="<table>Rows">;
                           the page then builds only the rows on screen (DataTables
                           deferRender): gtJsonRows() in static/js/global-table.js
                           (Parts GRN), or its own copy in templates/repair/l1.html.
Used by L1/L2 + RMA (routers/repair.py) and Parts GRN (routers/parts_grn.py).
"""
import re

_INDENT = re.compile(rb"\n[ \t]+")
_BLANKS = re.compile(rb"\n{2,}")


def slim(resp):
    """Drop template indentation and blank lines from a big queue page (2026-12-10
    speed-up): the L1/L2 page was ~1 MB of spaces for the browser to parse. Text
    inside <textarea> / <pre> is left alone."""
    body = resp.body
    if b"<textarea" in body or b"<pre" in body:
        parts = re.split(rb"(<(?:textarea|pre)\b.*?</(?:textarea|pre)>)", body, flags=re.S)
        body = b"".join(p if i % 2 else _BLANKS.sub(b"\n", _INDENT.sub(b"\n", p)) for i, p in enumerate(parts))
    else:
        body = _BLANKS.sub(b"\n", _INDENT.sub(b"\n", body))
    resp.body = body
    resp.headers["content-length"] = str(len(body))
    return resp


_TR = re.compile(rb"<tr\b([^>]*)>(.*?)</tr>", re.S)
_TD = re.compile(rb"<td\b([^>]*)>(.*?)</td>", re.S)
_ATTR = re.compile(rb'([\w:-]+)="([^"]*)"')


def rows_as_data(resp, table_id: str):
    """Big tables (2026-12-10 speed-up): move the table's rows out of the page
    into one JSON block. The browser then builds only the rows on screen (DataTables
    deferRender) instead of parsing and laying out every row of an 800-tag queue.
    Each row: {"a": <tr attributes>, "c": [[<td attributes>, <cell HTML>], ...]}.
    Falls back to the page as it was if the table is not found."""
    import html as _h, json as _json
    body = resp.body
    start = body.find(b'<table id="' + table_id.encode() + b'"')
    if start < 0:
        return resp
    tb0 = body.find(b"<tbody>", start)
    tb1 = body.find(b"</tbody>", tb0)
    if tb0 < 0 or tb1 < 0:
        return resp
    inner = body[tb0 + 7:tb1]

    def attrs(raw):
        return {k.decode(): _h.unescape(v.decode()) for k, v in _ATTR.findall(raw)}
    rows = []
    for tr_attrs, tr_inner in _TR.findall(inner):
        rows.append({"a": attrs(tr_attrs),
                     "c": [[attrs(ta), ti.decode().strip()] for ta, ti in _TD.findall(tr_inner)]})
    data = _json.dumps(rows, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    block = (b'<tbody></tbody>')
    script = ('<script type="application/json" id="' + table_id + 'Rows">' + data + "</script>").encode()
    tend = body.find(b"</table>", tb1)
    body = body[:tb0] + block + body[tb1 + 8:tend + 8] + script + body[tend + 8:]
    resp.body = body
    resp.headers["content-length"] = str(len(body))
    return resp


