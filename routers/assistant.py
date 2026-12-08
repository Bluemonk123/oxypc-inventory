"""OxyPC Assistant routes (2026-12-08, Pankaj) — the help chatbot on every page.

All GET and read-only. Each answer is limited to what the user's Permission
Matrix allows (services/assistant.py checks every category); file downloads
and exports check again here."""
import csv
import io

from fastapi import APIRouter, Depends, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_current_user
from database import get_db
from models.user import User
from services import assistant as A

async def _enabled():
    """Master Data → Global Visibility → "OxyPC Assistant (Chatbot)" switched off = no answers."""
    from models.role_permissions import get_cached_module_hidden
    if get_cached_module_hidden("assistant"):
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="OxyPC Assistant is switched off")


router = APIRouter(prefix="/assistant", tags=["assistant"], dependencies=[Depends(_enabled)])


def _filters(request: Request) -> dict:
    return {k[2:]: v for k, v in request.query_params.items() if k.startswith("f_") and v != ""}


@router.get("/ask")
async def ask(request: Request, q: str = "", cat: str = "", offset: int = 0,
              db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    try:
        await A.set_scope(db, current_user)
        out = await A.ask(db, current_user, text=q[:300], cat_key=cat, filters=_filters(request), offset=max(0, offset))
    except Exception as e:   # never break the chat window — say what failed
        import logging
        logging.getLogger("assistant").exception("assistant ask failed")
        await db.rollback()
        out = {"text": f"Sorry, I couldn't answer that ({type(e).__name__}). Try fewer words or a number."}
    return JSONResponse(jsonable_encoder(out))


@router.get("/open")
async def open_item(ref: str, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    try:
        await A.set_scope(db, current_user)
        out = await A.open_ref(db, current_user, ref)
    except Exception as e:
        import logging
        logging.getLogger("assistant").exception("assistant open failed")
        await db.rollback()
        out = {"text": f"Sorry, I couldn't open that ({type(e).__name__})."}
    return JSONResponse(jsonable_encoder(out))


@router.get("/download")
async def download(ref: str, f: str, db: AsyncSession = Depends(get_db),
                   current_user: User = Depends(get_current_user)):
    await A.set_scope(db, current_user)
    t = await A.download_target(db, current_user, ref, f)
    if not t:
        return Response("File not found, or " + A.DENY[0].lower() + A.DENY[1:], status_code=404, media_type="text/plain")
    path, name = t
    return FileResponse(path, filename=name, headers={"Cache-Control": "private, no-store"})


@router.get("/export")
async def export(request: Request, cat: str, db: AsyncSession = Depends(get_db),
                 current_user: User = Depends(get_current_user)):
    from services.audit_engine import audit
    from utils.timezone import app_now
    A.build()
    cat = A.EXPORT_ALIAS.get(cat, cat)
    if not A.can_export(current_user, cat):
        return Response(A.DENY, status_code=403, media_type="text/plain")
    await A.set_scope(db, current_user)
    f = dict(request.query_params)
    head, rows = await A.export_rows(db, current_user, cat, f)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(head)
    w.writerows(rows)
    await audit(db, "ASSISTANT_EXPORT", user=current_user, table_name=cat, record_id=f"rows:{len(rows)}",
                new_value={k: v for k, v in f.items() if k != "csrf_token"}, request=request)
    await db.commit()
    name = f"{A.CATS[cat]['label'].replace(' / ', '_').replace(' ', '_')}_{app_now():%Y%m%d_%H%M}.csv"
    return Response("﻿" + buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/table")
async def table(request: Request, cat: str, db: AsyncSession = Depends(get_db),
                current_user: User = Depends(get_current_user)):
    """"Show all" window: up to 1,000 rows of one list with the chat answer's filters
    (same permissions and own / team scope as the chat), plus its Download link."""
    from urllib.parse import urlencode
    A.build()
    if cat not in A.CATS or A.CATS[cat].get("no_open") and cat != "stagemove":
        return JSONResponse({"error": A.DENY}, status_code=404)
    if not A._perm(current_user, A.CATS[cat]["mods"]):
        return JSONResponse({"error": A.DENY, "deny": True}, status_code=403)
    await A.set_scope(db, current_user)
    f = {k: v for k, v in request.query_params.items() if k != "cat"}
    head, rows = await A.table_rows(db, current_user, cat, f)
    ek = A.EXPORT_ALIAS.get(cat, cat)
    dl = ("/assistant/export?" + urlencode(dict(f, cat=ek))) if A.can_export(current_user, ek) else None
    return JSONResponse(jsonable_encoder({"title": A.CATS[cat]["label"], "columns": head, "rows": rows,
                                          "capped": len(rows) >= 1000, "download": dl}))
