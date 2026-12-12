"""OxyPC Assistant routes (2026-12-08, Pankaj) — the help chatbot on every page.

All GET and read-only. Each answer is limited to what the user's Permission
Matrix allows (services/assistant.py checks every category); file downloads
and exports check again here."""
import csv
import io

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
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
        raise HTTPException(status_code=404, detail="The Assistant is switched off")


router = APIRouter(prefix="/assistant", tags=["assistant"], dependencies=[Depends(_enabled)])


def _filters(request: Request) -> dict:
    return {k[2:]: v for k, v in request.query_params.items() if k.startswith("f_") and v != ""}


@router.get("/ask")
async def ask(request: Request, q: str = "", cat: str = "", offset: int = 0, prev: str = "",
              db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    """prev (2026-12-11): the last question the chat answered, so a short
    follow-up ("and last month?", "only grade A") carries on from it."""
    import time as _time
    t0 = _time.perf_counter()          # answer time, saved with the question (2026-12-13)
    try:
        await A.set_scope(db, current_user)
        if q.strip() and not cat:      # a typed question: learning layer (services/assistant_learn.py)
            from services import assistant_learn as L
            out = await L.smart_ask(db, A, current_user, q[:300], prev[:300])
            ms = int((_time.perf_counter() - t0) * 1000)
            try:                       # remember the question; learn from re-asked ones
                out["qid"] = await L.log_query(db, A, current_user, q[:300], out, answer_ms=ms)
                await db.commit()
            except Exception:
                await db.rollback()
        else:
            out = await A.ask(db, current_user, text=q[:300], cat_key=cat, filters=_filters(request), offset=max(0, offset))
            if not q.strip() and not cat:          # the opening help: this user's frequent questions first
                from services import assistant_learn as L
                mine = await L.frequent_chips(db, current_user)
                if mine:
                    out["chips"] = mine + [c for c in (out.get("chips") or []) if c.lower() not in {m.lower() for m in mine}][:6]
    except Exception as e:   # never break the chat window — say what failed
        import logging
        logging.getLogger("assistant").exception("assistant ask failed")
        await db.rollback()
        out = {"text": f"Sorry, I couldn't answer that ({type(e).__name__}). Try fewer words or a number."}
    return JSONResponse(jsonable_encoder(out))


@router.get("/open")
async def open_item(ref: str, qid: str = "", db: AsyncSession = Depends(get_db),
                    current_user: User = Depends(get_current_user)):
    try:
        await A.set_scope(db, current_user)
        out = await A.open_ref(db, current_user, ref)
        if qid and not out.get("deny"):            # which record the answer led to (first one only)
            try:
                import uuid as _uuid
                from models.assistant_learning import AssistantQuery
                row = await db.get(AssistantQuery, _uuid.UUID(qid))
                if row is not None and row.username == current_user.username and not row.opened_ref:
                    row.opened_ref = ref[:80]
                    await db.commit()
            except Exception:
                await db.rollback()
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


# ── Learning (2026-12-11, Pankaj): thumbs up / down, and the admin page ──────
from auth.dependencies import verify_csrf  # noqa: E402
from templates_config import templates  # noqa: E402


@router.post("/feedback", dependencies=[Depends(verify_csrf)])
async def feedback(qid: str = Form(...), value: int = Form(...), db: AsyncSession = Depends(get_db),
                   current_user: User = Depends(get_current_user)):
    """Thumbs up (1) / down (-1) on the user's own answer."""
    import uuid as _uuid
    from models.assistant_learning import AssistantQuery
    try:
        row = await db.get(AssistantQuery, _uuid.UUID(qid))
    except ValueError:
        row = None
    if row is None or row.username != current_user.username or value not in (1, -1):
        return JSONResponse({"ok": False}, status_code=400)
    row.feedback = value
    await db.commit()
    return JSONResponse({"ok": True})


def _admin(user):
    if A.role_of(user) != "admin":
        raise HTTPException(status_code=403, detail="Admin only")


@router.get("/learning", response_class=HTMLResponse)
async def learning_page(request: Request, days: int = 30, db: AsyncSession = Depends(get_db),
                        current_user: User = Depends(get_current_user)):
    """Admin: what people ask, what was not answered, and the learned words."""
    _admin(current_user)
    from datetime import timedelta
    from sqlalchemy import func, select, case
    from models.assistant_learning import AssistantQuery as Q, AssistantLearned as LW
    from utils.timezone import app_now
    days = max(1, min(days, 365))
    since = app_now() - timedelta(days=days)
    tot, ok, up, down, users = (await db.execute(select(
        func.count(), func.coalesce(func.sum(case((Q.found.is_(True), 1), else_=0)), 0),
        func.coalesce(func.sum(case((Q.feedback == 1, 1), else_=0)), 0),
        func.coalesce(func.sum(case((Q.feedback == -1, 1), else_=0)), 0),
        func.count(func.distinct(Q.username))).where(Q.created_at >= since))).one()
    key = func.lower(Q.question)
    missed = (await db.execute(
        select(key, func.count(), func.count(func.distinct(Q.username)), func.max(Q.created_at))
        .where(Q.created_at >= since, Q.found.is_(False)).group_by(key)
        .order_by(func.count().desc(), func.max(Q.created_at).desc()).limit(200))).all()
    disliked = (await db.execute(
        select(Q.question, Q.asked_as, Q.username, Q.created_at).where(Q.created_at >= since, Q.feedback == -1)
        .order_by(Q.created_at.desc()).limit(100))).all()
    top = (await db.execute(
        select(func.lower(func.coalesce(Q.asked_as, Q.question)), func.count(), func.count(func.distinct(Q.username)))
        .where(Q.created_at >= since, Q.found.is_(True)).group_by(func.lower(func.coalesce(Q.asked_as, Q.question)))
        .order_by(func.count().desc()).limit(50))).all()
    # Answer times (2026-12-13): average, and the slowest answers first
    avg_ms, slow_n = (await db.execute(select(func.avg(Q.answer_ms), func.count(Q.answer_ms).filter(Q.answer_ms >= 3000))
                                       .where(Q.created_at >= since))).one()
    slow = (await db.execute(
        select(Q.question, Q.answer_ms, Q.username, Q.created_at).where(Q.created_at >= since, Q.answer_ms.isnot(None))
        .order_by(Q.answer_ms.desc()).limit(100))).all()
    words = (await db.execute(select(LW).order_by(
        case((LW.status == "pending", 0), (LW.status == "approved", 1), else_=2), LW.hits.desc(), LW.created_at.desc())
        .limit(500))).scalars().all()
    return templates.TemplateResponse("assistant/learning.html", {
        "request": request, "current_user": current_user, "days": days,
        "stats": {"total": tot, "found": ok, "pct": round(ok * 100 / tot) if tot else 0, "up": up, "down": down, "users": users},
        "missed": missed, "disliked": disliked, "top": top, "words": words,
        "slow": slow, "avg_ms": int(avg_ms) if avg_ms is not None else None, "slow_n": slow_n or 0,
        "msg": request.query_params.get("msg", ""), "err": request.query_params.get("err", "")})


@router.post("/learning/teach", dependencies=[Depends(verify_csrf)])
async def learning_teach(request: Request, phrase: str = Form(""), means: str = Form(""),
                         db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Admin teaches a word: `phrase` typed by people means `means`."""
    _admin(current_user)
    from urllib.parse import quote
    from sqlalchemy import select
    from models.assistant_learning import AssistantLearned as LW
    from services import assistant_learn as L
    from services.audit_engine import audit
    phrase, means = " ".join(phrase.lower().split())[:80], " ".join(means.lower().split())[:120]
    if len(phrase) < 2 or not means or phrase == means:
        return RedirectResponse("/assistant/learning?err=" + quote("Type the word people use and what it means."), status_code=302)
    await A.set_scope(db, current_user)
    if L.is_miss(await A.ask(db, current_user, text=means)):       # the meaning itself must find something
        return RedirectResponse("/assistant/learning?err=" + quote(
            f"“{means}” finds nothing either, so it was not saved. Use words the Assistant already answers."), status_code=302)
    row = (await db.execute(select(LW).where(LW.phrase == phrase, LW.means == means))).scalars().first()
    if row is None:
        row = LW(phrase=phrase, means=means, source="admin", hits=1, created_by=current_user.username)
        db.add(row)
    row.status, row.approved_by = "approved", current_user.username
    await audit(db, "ASSISTANT_WORD_TAUGHT", user=current_user, table_name="assistant_learned", record_id=phrase[:50],
                new_value={"phrase": phrase, "means": means}, request=request)
    await db.commit()
    L.forget_cache()
    return RedirectResponse("/assistant/learning?msg=" + quote(f"Saved: “{phrase}” now means “{means}”."), status_code=302)


@router.post("/learning/{word_id}/status", dependencies=[Depends(verify_csrf)])
async def learning_status(request: Request, word_id: str, status: str = Form(...),
                          db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Admin approves / rejects a learned word, or removes it."""
    _admin(current_user)
    import uuid as _uuid
    from urllib.parse import quote
    from models.assistant_learning import AssistantLearned as LW
    from services import assistant_learn as L
    from services.audit_engine import audit
    try:
        row = await db.get(LW, _uuid.UUID(word_id))
    except ValueError:
        row = None
    if row is None or status not in ("approved", "rejected", "delete"):
        return RedirectResponse("/assistant/learning?err=" + quote("Word not found."), status_code=302)
    old = {"phrase": row.phrase, "means": row.means, "status": row.status}
    await audit(db, "ASSISTANT_WORD_" + ("DELETED" if status == "delete" else status.upper()), user=current_user,
                table_name="assistant_learned", record_id=row.phrase[:50], old_value=old, request=request)
    if status == "delete":
        await db.delete(row)
    else:
        row.status, row.approved_by = status, current_user.username
    await db.commit()
    L.forget_cache()
    label = {"approved": "approved", "rejected": "rejected", "delete": "removed"}[status]
    return RedirectResponse("/assistant/learning?msg=" + quote(f"“{old['phrase']}” {label}."), status_code=302)
