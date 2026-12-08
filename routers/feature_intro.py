"""Feature Intro Modal (2026-12-08, Pankaj).

A carousel of "what's new" slides shown the first time a user opens a
feature. "Accept and Close" stores a per-user flag so it never shows again;
"Show Next Time" stores nothing, so it shows again next time.

The flag lives in the existing key/value AppSetting table
(key = "fi:<feature>:<user id without dashes>", fits String(50)), so no schema change.
"""
import re

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_current_user, verify_csrf
from database import get_db
from models.settings import AppSetting
from models.user import User

router = APIRouter(prefix="/feature-intro", tags=["feature-intro"])

_KEY_RE = re.compile(r"^[a-z0-9_]{1,12}$")


def _setting_key(feature: str, user: User) -> str:
    if not _KEY_RE.match(feature or ""):
        raise HTTPException(status_code=404)
    return f"fi:{feature}:{str(user.id).replace('-', '')}"   # max 3+12+1+32 = 48 chars


@router.get("/{feature}")
async def intro_status(feature: str, db: AsyncSession = Depends(get_db),
                       current_user: User = Depends(get_current_user)):
    """{"show": true} until this user has clicked Accept and Close."""
    key = _setting_key(feature, current_user)
    row = (await db.execute(select(AppSetting).where(AppSetting.key == key))).scalar_one_or_none()
    return JSONResponse({"show": row is None})


@router.post("/{feature}/accept", dependencies=[Depends(verify_csrf)])
async def intro_accept(feature: str, db: AsyncSession = Depends(get_db),
                       current_user: User = Depends(get_current_user)):
    """Accept and Close: don't show this feature's intro to this user again."""
    key = _setting_key(feature, current_user)
    row = (await db.execute(select(AppSetting).where(AppSetting.key == key))).scalar_one_or_none()
    if row is None:
        db.add(AppSetting(key=key, value="1", description="Feature intro accepted",
                          updated_by=(current_user.username or "")[:50]))
        await db.commit()
    return JSONResponse({"ok": True})
