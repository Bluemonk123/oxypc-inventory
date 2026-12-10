"""Telecaller End Users (2026-12-11, Pankaj): /telecaller-end-users.

Table: Customer Name, Phone, Email, Address, City, State, Added Date, Assigned,
Action (Edit / Delete). Add opens a window with the same fields; the current
user becomes the Assigned user.

Who sees what (same rule as Telecaller Lead): Admin and Manager roles see every
end user; everyone else only the ones assigned to them.
Module key "telecaller_end_users" — OFF by default for every role
(models/role_permissions.py DEFAULT_DISABLED_MODULES).
"""
import re
import uuid

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import require_module_perm, verify_csrf
from database import get_db
from models.telecaller_end_user import TelecallerEndUser
from models.user import User
from services.audit_engine import audit
from templates_config import templates

router = APIRouter()
MODULE = "telecaller_end_users"
view_perm = require_module_perm(MODULE, "enable")
INDIA_STATES = ['Andaman and Nicobar Islands', 'Andhra Pradesh', 'Arunachal Pradesh', 'Assam', 'Bihar', 'Chandigarh',
                'Chhattisgarh', 'Dadra and Nagar Haveli and Daman and Diu', 'Delhi', 'Goa', 'Gujarat', 'Haryana',
                'Himachal Pradesh', 'Jammu and Kashmir', 'Jharkhand', 'Karnataka', 'Kerala', 'Ladakh', 'Lakshadweep',
                'Madhya Pradesh', 'Maharashtra', 'Manipur', 'Meghalaya', 'Mizoram', 'Nagaland', 'Odisha', 'Puducherry',
                'Punjab', 'Rajasthan', 'Sikkim', 'Tamil Nadu', 'Telangana', 'Tripura', 'Uttar Pradesh', 'Uttarakhand',
                'West Bengal']


def sees_all(user) -> bool:
    role = str(getattr(user.role, "value", user.role) or "").lower()
    return role == "admin" or "manager" in role


def _back(msg=None, err=None):
    from urllib.parse import quote
    q = "/telecaller-end-users"
    if msg:
        q += "?msg=" + quote(msg)
    elif err:
        q += "?error=" + quote(err)
    return RedirectResponse(q, status_code=303)


async def _visible(db, user, item_id):
    try:
        row = await db.get(TelecallerEndUser, uuid.UUID(item_id))
    except (ValueError, TypeError):
        return None
    if row is None or row.is_trashed:
        return None
    if not sees_all(user) and row.assigned_to != user.username:
        return None
    return row


@router.get("/telecaller-end-users", response_class=HTMLResponse)
async def end_users_page(request: Request, db: AsyncSession = Depends(get_db),
                         current_user: User = Depends(view_perm)):
    q = select(TelecallerEndUser).where(TelecallerEndUser.is_trashed.isnot(True)).order_by(TelecallerEndUser.created_at.desc())
    if not sees_all(current_user):
        q = q.where(TelecallerEndUser.assigned_to == current_user.username)
    rows = (await db.execute(q)).scalars().all()
    names = {u: (n or u) for u, n in (await db.execute(select(User.username, User.full_name))).all()}
    return templates.TemplateResponse("telecaller_end_users/list.html", {
        "request": request, "current_user": current_user, "rows": rows, "names": names,
        "states": INDIA_STATES, "msg": request.query_params.get("msg"), "error": request.query_params.get("error"),
    })


@router.post("/telecaller-end-users/save", dependencies=[Depends(verify_csrf)])
async def save_end_user(request: Request, item_id: str = Form(""), customer_name: str = Form(""),
                        phone: str = Form(""), email: str = Form(""), address: str = Form(""),
                        city: str = Form(""), state: str = Form(""),
                        db: AsyncSession = Depends(get_db), current_user: User = Depends(view_perm)):
    """Add (no item_id: Add tick) or Edit (item_id: Edit tick) an end user."""
    from models.role_permissions import has_perm
    role = str(getattr(current_user.role, "value", current_user.role))
    if not has_perm(role, MODULE, "edit" if item_id else "add"):
        return _back(err="You don't have rights to do that.")
    name = " ".join((customer_name or "").split())[:200]
    if not name:
        return _back(err="Customer Name is required.")
    phone = re.sub(r"[^\d+]", "", phone or "")[:20] or None
    email = (email or "").strip()[:150] or None
    if email and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        return _back(err="That email address doesn't look right.")
    vals = {"customer_name": name, "phone": phone, "email": email,
            "address": (address or "").strip()[:1000] or None, "city": (city or "").strip()[:100] or None,
            "state": (state or "").strip()[:100] or None}
    if item_id:
        row = await _visible(db, current_user, item_id)
        if row is None:
            return _back(err="That end user no longer exists.")
        old = {k: getattr(row, k) for k in vals}
        for k, v in vals.items():
            setattr(row, k, v)
        await audit(db, "TELECALLER_END_USER_EDIT", user=current_user, table_name="telecaller_end_users",
                    record_id=str(row.id), old_value=old, new_value=vals, request=request)
        await db.commit()
        return _back(msg=f"{name} saved.")
    row = TelecallerEndUser(**vals, assigned_to=current_user.username, created_by=current_user.username)
    db.add(row)
    await db.flush()
    await audit(db, "TELECALLER_END_USER_ADD", user=current_user, table_name="telecaller_end_users",
                record_id=str(row.id), new_value=dict(vals, assigned_to=current_user.username), request=request)
    await db.commit()
    return _back(msg=f"{name} added.")


@router.post("/telecaller-end-users/{item_id}/delete", dependencies=[Depends(verify_csrf)])
async def delete_end_user(item_id: str, request: Request, db: AsyncSession = Depends(get_db),
                          current_user: User = Depends(require_module_perm(MODULE, "delete"))):
    row = await _visible(db, current_user, item_id)
    if row is None:
        return _back(err="That end user no longer exists.")
    await audit(db, "TELECALLER_END_USER_DELETE", user=current_user, table_name="telecaller_end_users",
                record_id=str(row.id), old_value={"customer_name": row.customer_name, "phone": row.phone,
                                                  "email": row.email, "city": row.city, "state": row.state,
                                                  "assigned_to": row.assigned_to}, request=request)
    row.is_trashed = True
    await db.commit()
    return _back(msg=f"{row.customer_name} deleted.")
