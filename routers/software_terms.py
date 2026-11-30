"""Software Terms (2026-11-29) — Data Safety, Privacy Terms, Data Grievance,
Software Policies and any page an editor adds. See services/software_terms.py.

GET  /terms/                 first page
GET  /terms/{slug}           read (any logged-in user)
GET  /terms/p/{slug}         read without login — only pages marked public
GET  /terms/{slug}/edit      edit form (edit right)
POST /terms/{slug}/save      save title / text / public (edit right)
POST /terms/new              add a page (add right)
POST /terms/{slug}/delete    remove a page (delete right)
"""
from urllib.parse import quote_plus

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_current_user, verify_csrf
from database import get_db
from models.user import User
from services import software_terms as st
from services.audit_engine import audit
from templates_config import templates
from utils.simple_md import render

router = APIRouter(prefix="/terms", tags=["software-terms"])

_ICONS = ["bi-shield-lock", "bi-file-earmark-lock", "bi-person-raised-hand", "bi-journal-check",
          "bi-file-earmark-text", "bi-info-circle", "bi-exclamation-triangle", "bi-people", "bi-cookie"]


def _find(pages, slug):
    return next((p for p in pages if p["slug"] == slug), None)


def _back(slug, msg="", err=False):
    q = ("?error=" if err else "?success=") + quote_plus(msg) if msg else ""
    return RedirectResponse(f"/terms/{slug}{q}", status_code=302)


@router.get("/", response_class=HTMLResponse)
async def terms_home(current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    pages = await st.load_pages(db)
    return RedirectResponse(f"/terms/{pages[0]['slug']}" if pages else "/dashboard", status_code=302)


@router.get("/p/{slug}", response_class=HTMLResponse)
async def terms_public(slug: str, request: Request, db: AsyncSession = Depends(get_db)):
    pages = await st.load_pages(db)
    page = _find(pages, slug)
    if not page or not page.get("public"):
        raise HTTPException(status_code=404)
    text, by, at = await st.get_text(db, slug)
    return templates.TemplateResponse(request, "terms/public.html", {
        "page": page, "body": render(text), "updated_at": at,
        "public_pages": [p for p in pages if p.get("public")]})


@router.get("/{slug}", response_class=HTMLResponse)
async def terms_view(slug: str, request: Request, current_user: User = Depends(get_current_user),
                     db: AsyncSession = Depends(get_db)):
    pages = await st.load_pages(db)
    page = _find(pages, slug)
    if not page:
        raise HTTPException(status_code=404)
    text, by, at = await st.get_text(db, slug)
    return templates.TemplateResponse(request, "terms/view.html", {
        "current_user": current_user, "pages": pages, "page": page, "body": render(text),
        "updated_by": by, "updated_at": at, "is_draft": by is None,
        "can_edit": st.can_edit(current_user, "edit"), "can_add": st.can_edit(current_user, "add"),
        "can_delete": st.can_edit(current_user, "delete"), "icons": _ICONS,
        "success": request.query_params.get("success"), "error": request.query_params.get("error")})


@router.get("/{slug}/edit", response_class=HTMLResponse)
async def terms_edit(slug: str, request: Request, current_user: User = Depends(get_current_user),
                     db: AsyncSession = Depends(get_db)):
    if not st.can_edit(current_user, "edit"):
        return _back(slug, "You don't have permission to edit Software Terms.", err=True)
    pages = await st.load_pages(db)
    page = _find(pages, slug)
    if not page:
        raise HTTPException(status_code=404)
    text, by, at = await st.get_text(db, slug)
    return templates.TemplateResponse(request, "terms/edit.html", {
        "current_user": current_user, "pages": pages, "page": page, "text": text,
        "icons": _ICONS, "preview": render(text)})


@router.post("/{slug}/save", dependencies=[Depends(verify_csrf)])
async def terms_save(slug: str, request: Request, title: str = Form(""), text: str = Form(""),
                     icon: str = Form(""), public: str = Form(""),
                     current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if not st.can_edit(current_user, "edit"):
        return _back(slug, "You don't have permission to edit Software Terms.", err=True)
    pages = await st.load_pages(db)
    page = _find(pages, slug)
    if not page:
        raise HTTPException(status_code=404)
    title = title.strip()[:60] or page["title"]
    if len(text) > 100_000:
        return _back(slug, "Text is too long (max 100,000 characters).", err=True)
    old = {"title": page["title"], "public": page.get("public", False)}
    page["title"] = title
    page["icon"] = icon if icon in _ICONS else page.get("icon", "bi-file-earmark-text")
    page["public"] = public in ("1", "on", "true")
    await st.save_pages(db, pages, current_user.username)
    await st.set_text(db, slug, text, current_user.username)
    await audit(db, "SOFTWARE_TERMS_EDIT", user=current_user, table_name="app_settings", record_id=slug,
                old_value=old, new_value={"title": title, "public": page["public"], "chars": len(text)},
                request=request)
    await db.commit()
    return _back(slug, "Saved.")


@router.post("/new", dependencies=[Depends(verify_csrf)])
async def terms_new(request: Request, title: str = Form(""),
                    current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    pages = await st.load_pages(db)
    first = pages[0]["slug"] if pages else "data-safety"
    if not st.can_edit(current_user, "add"):
        return _back(first, "You don't have permission to add Software Terms pages.", err=True)
    title = title.strip()[:60]
    if not title:
        return _back(first, "Enter a page name.", err=True)
    base = slug = st.slugify(title)
    n = 2
    while _find(pages, slug) or slug in ("p", "new"):
        slug = f"{base[:36]}-{n}"; n += 1
    pages.append({"slug": slug, "title": title, "icon": "bi-file-earmark-text", "public": False})
    await st.save_pages(db, pages, current_user.username)
    await st.set_text(db, slug, f"# {title}\n\n", current_user.username)
    await audit(db, "SOFTWARE_TERMS_ADD", user=current_user, table_name="app_settings", record_id=slug,
                new_value={"title": title}, request=request)
    await db.commit()
    return RedirectResponse(f"/terms/{slug}/edit", status_code=302)


@router.post("/{slug}/delete", dependencies=[Depends(verify_csrf)])
async def terms_delete(slug: str, request: Request,
                       current_user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if not st.can_edit(current_user, "delete"):
        return _back(slug, "You don't have permission to delete Software Terms pages.", err=True)
    pages = await st.load_pages(db)
    page = _find(pages, slug)
    if not page:
        raise HTTPException(status_code=404)
    text, _, _ = await st.get_text(db, slug)
    # Audit before the delete — the text is gone after commit
    await audit(db, "SOFTWARE_TERMS_DELETE", user=current_user, table_name="app_settings", record_id=slug,
                old_value={"title": page["title"], "text": text[:4000]}, request=request)
    pages = [p for p in pages if p["slug"] != slug]
    await st.save_pages(db, pages, current_user.username)
    await st.delete_text(db, slug)
    await db.commit()
    nxt = pages[0]["slug"] if pages else None
    return RedirectResponse(f"/terms/{nxt}?success=" + quote_plus("Page deleted.") if nxt else "/dashboard",
                            status_code=302)
