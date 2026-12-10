"""Warranty / rental / returnable period for the printed invoices' info box
(2026-12-10, Pankaj): what the customer gets, with a clear start and end date."""
from datetime import timedelta

from utils.warranty import WARRANTY_DURATIONS


def _nice(code: str) -> str:
    """'6_months' -> '6 Months'."""
    return " ".join(w.capitalize() for w in (code or "").replace("_", " ").split())


def sale_period(sales: list) -> dict:
    """Warranty of the sales on one invoice. Tags with different warranties are
    listed one line each; tags with no warranty picked say so."""
    rows = {}
    for s in sales:
        wt = (getattr(s, "warranty_type", None) or "none").strip()
        start = getattr(s, "sold_at", None)
        end = getattr(s, "warranty_expires_at", None)
        days = getattr(s, "warranty_days", None)
        if not end and start:
            if days:
                end = start + timedelta(days=int(days))
            elif WARRANTY_DURATIONS.get(wt):
                end = start + WARRANTY_DURATIONS[wt]
        if wt == "none" and not end:
            key = ("No warranty", None, None)
        else:
            dur = _nice(wt) if wt != "none" else (f"{days} Days" if days else "")
            key = (dur or "Warranty", start.date() if start else None, end.date() if end else None)
        rows.setdefault(key, 0)
        rows[key] += 1
    multi = len(rows) > 1
    return {"title": "Warranty", "rows": [
        {"duration": k[0], "start": k[1], "end": k[2], "count": n if multi else None}
        for k, n in rows.items()]}


def rental_period(r, duration_text: str) -> dict:
    kind = "Returnable" if getattr(r, "rental_type", "") == "returnable" else "Rental"
    return {"title": f"{kind} Period", "rows": [
        {"duration": duration_text, "start": r.start_date, "end": r.end_date, "count": None}]}
