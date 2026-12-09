"""Installable Inventory Lifecycle app (PWA, 2026-12-09, Pankaj).

Phones can add the app to the home screen straight from the website — no
Play Store. The manifest and icons live in static/app/; the service worker is
served here from /sw.js so its scope covers the whole app (a /static path
would limit it to /static). Public on purpose: the login page registers it too.
"""
import os

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse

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
