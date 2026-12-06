"""Short amounts for screens (2026-12-06, Pankaj).

Above 99,999 an amount is shown as NN.NN Lk (lakh), NN.NN Cr (crore) or
NN.NN Ar (arab = 100 crore). Documents, prints and export files keep the full
value (templates_config.inr). Used by the | amt Jinja filter and the dashboard
widgets; static/js/amounts.js does the same in the browser (oxyAmt).
"""


def inr(value, decimals=0):
    """Jinja2 filter: Indian digit grouping (last 3 digits, then pairs) —
    e.g. 166807419 -> "16,68,07,419" instead of the Western "166,807,419"."""
    try:
        value = float(value or 0)
    except (TypeError, ValueError):
        value = 0.0
    negative = value < 0
    value = abs(value)
    if decimals:
        int_part, _, dec_part = f"{value:.{decimals}f}".partition(".")
    else:
        int_part, dec_part = str(int(round(value))), ""
    if len(int_part) <= 3:
        grouped = int_part
    else:
        last3, rest = int_part[-3:], int_part[:-3]
        parts = []
        while len(rest) > 2:
            parts.insert(0, rest[-2:])
            rest = rest[:-2]
        if rest:
            parts.insert(0, rest)
        grouped = ",".join(parts) + "," + last3
    result = grouped + (f".{dec_part}" if dec_part else "")
    return ("-" + result) if negative else result


def amt_text(value, decimals=0):
    """Plain-text short amount (dashboard widget labels, SVG)."""
    return _short(value, decimals)


def amt(value, decimals=0):
    """Jinja2 | amt: the short amount on screen, with the full figure kept as
    the element's text (2026-12-06). Above 99,999 it renders
    <span class="oxy-amt" data-s="1.23 Lk" title="1,23,456"><span class="oxy-amt-f">1,23,456</span></span>;
    CSS (app.css .oxy-amt) draws data-s and visually hides the full text, so copy,
    search, sorting and every in-page Excel/CSV export still read 1,23,456.
    Below a lakh: the plain Indian grouping."""
    from markupsafe import Markup, escape
    short = _short(value, decimals)
    full = inr(value, decimals)
    if short == full:
        return short
    return Markup('<span class="oxy-amt" data-s="%s" title="%s"><span class="oxy-amt-f">%s</span></span>') % (
        escape(short), escape(full), escape(full))


def _short(value, decimals=0):
    """Amounts ON SCREEN (2026-12-06, Pankaj): above 99,999
    the amount is shortened — 1,23,456 -> "1.23 Lk", 12,34,56,789 -> "12.35 Cr",
    1,23,45,67,89,012 -> "1.23 Ar" (Arab = 100 Cr). Smaller amounts use the
    normal Indian grouping (inr). Documents, prints and export files keep the
    full value: they use | inr, never | amt."""
    try:
        v = float(value or 0)
    except (TypeError, ValueError):
        return inr(value, decimals)
    a = abs(v)
    if a < 100000:
        return inr(v, decimals)
    units = ((1e5, "Lk"), (1e7, "Cr"), (1e9, "Ar"))
    i = 2 if a >= 1e9 else 1 if a >= 1e7 else 0
    n = round(a / units[i][0], 2)
    if n >= 100 and i < 2:                    # 99.999 Lk rounds to 100.00 -> 1.00 Cr
        i += 1
        n = round(a / units[i][0], 2)
    return ("-" if v < 0 else "") + f"{n:.2f} {units[i][1]}"
