"""Per-line GST for Tax Invoice / Rental Invoice tables (2026-12-10, Pankaj).

Each line gets its own CGST + SGST (same state) or IGST (other state) at the
invoice's rate. The rounding paisa goes on the last line, so the lines add up
exactly to the invoice's taxable amount, GST and Grand Total.
"""
from decimal import Decimal, ROUND_HALF_UP

_P = Decimal("0.01")


def _d(v) -> Decimal:
    return Decimal(str(v or 0))


def split_tax(taxables: list, gst: dict | None, gross: list | None = None) -> tuple[list[dict], dict]:
    """taxables: each line's taxable value, in table order. gross (optional):
    each line's GST-inclusive amount — then a line's GST is exactly gross −
    taxable, so its Total matches what was entered (the halves still add up to
    the invoice's CGST / SGST, paisa on the last line).
    Returns (one dict per line, totals dict) with keys taxable / cgst / sgst / igst / total."""
    if not gst or not taxables:
        return [], {}
    intra = bool(gst.get("intra_state"))
    keys = ("cgst", "sgst") if intra else ("igst",)
    rate = {k: _d(gst.get(f"{k}_rate")) for k in keys}
    want = {k: _d(gst.get(k)) for k in keys}
    out, run = [], {k: Decimal(0) for k in keys}
    n = len(taxables)
    for i, t in enumerate(taxables):
        t = _d(t)
        row = {"taxable": float(t), "cgst": 0.0, "sgst": 0.0, "igst": 0.0}
        tot = t
        if gross is not None:
            line_tax = _d(gross[i]) - t
            if intra:
                c = (want["cgst"] - run["cgst"]) if i == n - 1 else (line_tax / 2).quantize(_P, rounding=ROUND_HALF_UP)
                vals = {"cgst": c, "sgst": line_tax - c}
            else:
                vals = {"igst": line_tax}
        else:
            vals = {k: ((want[k] - run[k]) if i == n - 1 else (t * rate[k] / 100).quantize(_P, rounding=ROUND_HALF_UP))
                    for k in keys}
        for k in keys:
            v = vals[k]
            run[k] += v
            row[k] = float(v)
            tot += v
        row["total"] = float(tot)
        out.append(row)
    totals = {k: round(sum(r[k] for r in out), 2) for k in ("taxable", "cgst", "sgst", "igst", "total")}
    return out, totals
