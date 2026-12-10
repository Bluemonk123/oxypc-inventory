"""Ship To address from the sale / rental forms (2026-12-10, Pankaj)."""


def ship_fields(different: str, address: str, city: str, state: str) -> dict:
    """Columns for Sale / RentalRecord. Same Ship Address (or a blank address)
    stores ship_to_different=False and nothing else, so Ship To = Bill To."""
    diff = (different or "").strip() in ("1", "true", "on", "yes")
    addr = (address or "").strip()
    if not diff or not addr:
        return {"ship_to_different": False, "ship_address": None, "ship_city": None, "ship_state": None}
    return {"ship_to_different": True, "ship_address": addr[:500],
            "ship_city": ((city or "").strip()[:100] or None), "ship_state": ((state or "").strip()[:100] or None)}
