"""Complaint button in the top bar (2026-12-23, Pankaj). Open to every
signed-in user, like Raise Ticket. See services/complaints.py."""
import uuid

from fastapi import APIRouter, Depends, Form
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_current_user, verify_csrf
from database import get_db
from models.device import Device, DeviceStage
from models.notes_history import NotesHistory
from models.user import User
from services.audit_engine import audit
from services.complaints import NOTE_TYPE
from utils.timezone import app_now

router = APIRouter(tags=["complaints"])

# Not in our hands: taking these back needs its own page first.
_BLOCKED = {
    DeviceStage.sold: "is Sold. Take it back with Customer Return first.",
    DeviceStage.on_rent: "is On Rent. Return the rental first.",
    DeviceStage.scrapped: "is Scrapped.",
    DeviceStage.scrap_for_sale: "is in Scrap for Sale.",
}


@router.post("/complaints/add", dependencies=[Depends(verify_csrf)])
async def add_complaint(barcode: str = Form(...), reason: str = Form(default=""), notes: str = Form(default=""),
                        db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    from routers.cosmetic import FAIL_REASON_TO_DEPT
    from routers.stock import _move_to_stage_unassigned
    barcode, reason, notes = barcode.strip(), reason.strip(), notes.strip()[:500]

    def no(msg, code=400):
        return JSONResponse({"ok": False, "error": msg}, status_code=code)
    if reason not in FAIL_REASON_TO_DEPT:
        return no("Pick the Complaint reason (Hardware, Software or Cosmetic).")
    d = (await db.execute(select(Device).where(
        func.upper(Device.barcode) == barcode.upper(), Device.is_active.is_(True), Device.is_trashed.isnot(True)
    ).order_by(Device.updated_at.desc()).limit(1).with_for_update())).scalar_one_or_none()
    if d is None:
        return no(f"Tag {barcode} not found.", 404)
    if d.current_stage in _BLOCKED:
        return no(f"{d.barcode} {_BLOCKED[d.current_stage]}")
    prev = d.current_stage
    db.add(NotesHistory(id=uuid.uuid4(), record_type="device", record_id=str(d.id), device_id=d.id, note_type=NOTE_TYPE,
                        note_text=notes or "—", category=reason, stage=getattr(prev, "value", prev),
                        written_by=current_user.username, written_at=app_now(), source=f"Complaint ({d.barcode})"))
    await audit(db, action="COMPLAINT_ADDED", user=current_user, table_name="devices", record_id=str(d.id),
                new_value={"tag": d.barcode, "reason": reason, "notes": notes, "from_stage": getattr(prev, "value", prev)})
    tag = d.barcode
    if prev == DeviceStage.trc_production:                 # already there: only the complaint
        await db.commit()
        return JSONResponse({"ok": True, "tag": tag, "moved": False})
    await _move_to_stage_unassigned(db, d, DeviceStage.trc_production.value, current_user, keep_location=True,
                                    note=f"Complaint — {reason}" + (f": {notes}" if notes else ""))
    return JSONResponse({"ok": True, "tag": tag, "moved": True})
