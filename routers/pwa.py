"""Installable Inventory Lifecycle app (PWA, 2026-12-09, Pankaj).

Phones can add the app to the home screen straight from the website — no
Play Store. The manifest and icons live in static/app/; the service worker is
served here from /sw.js so its scope covers the whole app (a /static path
would limit it to /static). Public on purpose: the login page registers it too.
"""
import os

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_current_user, verify_csrf
from database import get_db
from models.user import User

from config import BASE_DIR

router = APIRouter(tags=["pwa"])


@router.get("/sw.js", include_in_schema=False)
async def service_worker():
    return FileResponse(os.path.join(BASE_DIR, "static", "app", "sw.js"),
                        media_type="application/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


@router.get("/app-version", include_in_schema=False)
async def app_version():
    """Current build id (templates_config.APP_BUILD). The installed app polls it
    and shows "Update" when it differs from the build its page was loaded with.
    Public: just a number, no data."""
    from templates_config import APP_BUILD
    return JSONResponse({"build": APP_BUILD}, headers={"Cache-Control": "no-store"})


@router.get("/app-start", include_in_schema=False)
async def app_start():
    """Installed app start page (2026-12-09): the Inventory Lifecycle loading
    screen (logo, name, green bar) shows at once and stays until the user's home
    page has loaded ("/" sends them there, or to the login page)."""
    return FileResponse(os.path.join(BASE_DIR, "static", "app", "start.html"),
                        media_type="text/html", headers={"Cache-Control": "no-cache"})


# iPhone app installed (2026-12-13, Pankaj): on iPhone the Home Screen app and
# Safari keep separate storage, so Safari never knows the app was added and kept
# offering "Install". The installed app tells the server once it is opened by a
# signed-in user (app_settings key "pwa_app:<username>", no new table), and the
# Safari pages ask before showing the Install prompt.
def _app_key(username: str) -> str:
    return ("pwa_app:" + (username or ""))[:50]


@router.get("/app-installed", include_in_schema=False)
async def app_installed(db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    from models.settings import AppSetting
    row = await db.get(AppSetting, _app_key(current_user.username))
    return JSONResponse({"installed": row is not None}, headers={"Cache-Control": "no-store"})


@router.post("/app-installed", include_in_schema=False, dependencies=[Depends(verify_csrf)])
async def app_installed_mark(db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    from models.settings import AppSetting
    from utils.timezone import app_now
    key = _app_key(current_user.username)
    row = await db.get(AppSetting, key)
    if row is None:
        db.add(AppSetting(key=key, value=app_now().strftime("%Y-%m-%d"),
                          description="Installed app opened on iPhone / iPad", updated_by=current_user.username))
    else:
        row.value = app_now().strftime("%Y-%m-%d")
    await db.commit()
    return JSONResponse({"ok": True})
