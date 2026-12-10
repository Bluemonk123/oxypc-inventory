"""L1/L2 + RMA queue pages send their rows as data (2026-12-10 speed-up,
routers/repair.py _rows_as_data). expand() puts them back into the table as
<tr>/<td> HTML so tests can keep matching rows the way the browser shows them."""
import html as _h
import json


def expand(page: str, table_id: str = "l1Table") -> str:
    marker = '<script type="application/json" id="%sRows">' % table_id
    if marker not in page:
        return page
    data = page.split(marker, 1)[1].split("</script>", 1)[0]
    rows = json.loads(data)

    def attrs(d):
        return "".join(' %s="%s"' % (k, _h.escape(v, quote=True)) for k, v in d.items())
    body = "".join("<tr%s>%s</tr>" % (attrs(r["a"]), "".join("<td%s>%s</td>" % (attrs(a), c) for a, c in r["c"]))
                   for r in rows)
    start = page.find('<table id="%s"' % table_id)
    tb = page.find("<tbody></tbody>", start)
    if tb < 0:
        return page
    return page[:tb] + "<tbody>" + body + "</tbody>" + page[tb + len("<tbody></tbody>"):]
