"""Installable Inventory Lifecycle app (PWA, 2026-12-09, Pankaj).

Phones can add the app to the home screen straight from the website — no
Play Store. The manifest and icons live in static/app/; the service worker is
served here from /sw.js so its scope covers the whole app (a /static path
would limit it to /static). Public on purpose: the login page registers it too.
"""
import os

from fastapi import APIRouter
from fastapi.responses import FileResponse

from config import BASE_DIR

router = APIRouter(tags=["pwa"])


@router.get("/sw.js", include_in_schema=False)
async def service_worker():
    return FileResponse(os.path.join(BASE_DIR, "static", "app", "sw.js"),
                        media_type="application/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})
