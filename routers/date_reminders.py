"""Date reminders (2026-12-08, Pankaj) — see services/date_reminders.py.

GET  /date-reminders/due     reminders due now for the signed-in user (polled by static/js/date-reminders.js)
GET  /date-reminders/item    brief details of one record, for the Extend pop-up
POST /date-reminders/extend  move the record's Expected Close / Delivery Date to a future date
"""
from datetime import datetime

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_current_user, verify_csrf
from database import get_db
from models.user import User
from services.audit_engine import audit
from services import date_reminders as dr
from utils.timezone import app_now

router = APIRouter(prefix="/date-reminders", tags=["date_reminders"], dependencies=[Depends(verify_csrf)])

_NO_STORE = {"Cache-Control": "no-store"}


def _can_edit(user, kind) -> bool:
    from templates_config import templates
    return bool(templates.env.globals["can"](user, dr.KINDS[kind]["module"], "edit"))


@router.get("/due")
async def reminders_due(db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    items = await dr.due_for(db, current_user.username)
    for it in items:
        it["can_extend"] = _can_edit(current_user, it["kind"])
    return JSONResponse({"items": items}, headers=_NO_STORE)


@router.get("/item")
async def reminder_item(kind: str = Query(""), id: str = Query(""),
                        db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    rec, item = await dr.get_one(db, kind, id)
    if not rec:
        return JSONResponse({"error": "Record not found."}, status_code=404, headers=_NO_STORE)
    item["can_extend"] = _can_edit(current_user, kind)
    item["min_date"] = app_now().date().isoformat()
    return JSONResponse(item, headers=_NO_STORE)


@router.post("/extend")
async def reminder_extend(request: Request, kind: str = Form(""), id: str = Form(""), new_date: str = Form(""),
                          db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    rec, item = await dr.get_one(db, kind, id)
    if not rec:
        return JSONResponse({"ok": False, "error": "Record not found."}, status_code=404)
    if not _can_edit(current_user, kind):
        return JSONResponse({"ok": False, "error": "You don't have Edit permission for this record."}, status_code=403)
    try:
        nd = datetime.strptime((new_date or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return JSONResponse({"ok": False, "error": "Pick a valid date."}, status_code=400)
    if nd <= app_now().date():
        return JSONResponse({"ok": False, "error": "Pick a future date."}, status_code=400)
    field = dr.date_field(kind)
    old = getattr(rec, field)
    setattr(rec, field, nd)
    await audit(db, user=current_user, action="DATE_EXTENDED", table_name=rec.__tablename__, record_id=str(rec.id),
                old_value={field: old.isoformat() if old else None}, new_value={field: nd.isoformat()},
                notes=f"{item['label']} {item['number']}: {item['date_label']} "
                      f"{old.strftime('%d-%m-%Y') if old else '—'} -> {nd.strftime('%d-%m-%Y')}",
                request=request)
    await db.commit()
    return JSONResponse({"ok": True, "date_text": nd.strftime("%d-%m-%Y"), "date": nd.isoformat(),
                         "message": f"{item['date_label']} of {item['number']} set to {nd.strftime('%d-%m-%Y')}."})
