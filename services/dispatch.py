"""Dispatch From helpers (2026-12-10, Pankaj) — see models/dispatch_location.py."""
import uuid
from sqlalchemy import select
from models.dispatch_location import DispatchLocation


async def active_locations(db):
    return (await db.execute(select(DispatchLocation).where(DispatchLocation.is_active.isnot(False))
                             .order_by(DispatchLocation.business_name))).scalars().all()


async def apply_dispatch(db, obj, location_id) -> None:
    """Copy the picked location onto a Sale / RentalRecord (or clear it)."""
    loc = None
    try:
        if location_id:
            loc = await db.get(DispatchLocation, uuid.UUID(str(location_id)))
    except (ValueError, TypeError):
        loc = None
    obj.dispatch_location_id = loc.id if loc else None
    obj.dispatch_name = loc.business_name if loc else None
    obj.dispatch_address = loc.address if loc else None
    obj.dispatch_state = loc.state if loc else None


async def dispatch_snapshot(db, location_id) -> dict:
    """The four Dispatch From columns for a new Sale / RentalRecord."""
    loc = None
    try:
        if location_id:
            loc = await db.get(DispatchLocation, uuid.UUID(str(location_id)))
    except (ValueError, TypeError):
        loc = None
    if loc is None:
        return {"dispatch_location_id": None, "dispatch_name": None, "dispatch_address": None, "dispatch_state": None}
    return {"dispatch_location_id": loc.id, "dispatch_name": loc.business_name,
            "dispatch_address": loc.address, "dispatch_state": loc.state}
