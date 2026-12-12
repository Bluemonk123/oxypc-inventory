"""White-label Settings page (2026-12-12, Pankaj) — services/whitelabel.py.

GET  /admin/white-label           the page: company, brand, logos, app, and links
                                  to every other setup page a new company needs
POST /admin/white-label/save      text fields
POST /admin/white-label/image     one logo / icon upload, or back to built-in
GET  /brand/asset/{kind}          the saved logo / icon (public: the login
                                  screen and the installable app need it)
"""
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_current_user, verify_csrf
from database import get_db
from models.user import User
from services import whitelabel as W
from templates_config import templates

router = APIRouter(tags=["whitelabel"])
PAGE = "/admin/white-label"

# Every other page where something changes for a different company.
# (title, url, icon, what to change there)
LINKS = [
    ("Company and documents", [
        ("Company Setting", "/settings", "bi-building",
         "Billing entities: name, address, GSTIN, bank details, document logo, payment terms, dispatch locations."),
        ("Terms & Conditions", "/admin/terms-conditions", "bi-file-earmark-text",
         "Policy text printed with invoices, quotations, purchase and sales orders."),
        ("Master Data", "/admin/master?main_tab=dropdowns", "bi-list-check",
         "Entity names, brands, categories, zones and every other dropdown."),
        ("Cost Config", "/admin/cost-config", "bi-calculator", "Costing rules used in pricing and P&L."),
    ]),
    ("Look and wording", [
        ("System Colors", "/admin/extra-settings?tab=system_colors", "bi-palette",
         "Primary, accent and page colours for light and dark theme."),
        ("Sidebar Config", "/admin/extra-settings?tab=sidebar_config", "bi-list-ul",
         "Rename, reorder or hide sidebar sections and pages."),
        ("Page Title Config", "/admin/extra-settings?tab=page_titles", "bi-layout-text-sidebar",
         "The title shown at the top of each page."),
    ]),
    ("Messages", [
        ("Email", "/admin/extra-settings?tab=email", "bi-envelope",
         "Sending account (SMTP), sender name and who receives alerts."),
        ("WhatsApp", "/whatsapp", "bi-whatsapp", "Link the company's WhatsApp number and message templates."),
    ]),
    ("People and access", [
        ("Users", "/admin/users", "bi-people", "Create the company's users and map them to entities."),
        ("Permission Matrix", "/admin/master?main_tab=permissions", "bi-shield-check",
         "Roles and what each role can open, add, edit, delete or export."),
        ("Sign-in security (MFA)", "/admin/master?main_tab=mfa", "bi-phone", "Second-step sign-in for admins."),
        ("Attendance & Group Config", "/admin/attendance-config", "bi-diagram-3",
         "Teams, managers and attendance rules."),
        ("Trade Partner Settings", "/trade-partner/settings", "bi-shop", "Partner portal name and rules."),
    ]),
]


def _guard(user):
    if not W.may_manage(user):
        raise HTTPException(status_code=403, detail="Owner / admin only")


@router.get(PAGE, response_class=HTMLResponse)
async def page(request: Request, db: AsyncSession = Depends(get_db),
               current_user: User = Depends(get_current_user)):
    _guard(current_user)
    saved = await W.stored(db)
    vals = await W.get(db, fresh=True)
    custom = sum(1 for k in list(W.DEFAULTS) + list(W.IMAGE_KEYS) if (saved.get(k) or "").strip())
    return templates.TemplateResponse("admin/whitelabel.html", {
        "request": request, "current_user": current_user, "v": vals, "saved": saved, "custom": custom,
        "company": W.COMPANY, "brand": W.BRAND, "app": W.APP, "images": W.IMAGES, "links": LINKS,
        "defaults": W.DEFAULTS, "owner_only": bool(W.owners()), "own_install": W.OWN_INSTALL,
        "msg": request.query_params.get("msg"), "err": request.query_params.get("err")})


@router.post(PAGE + "/save", dependencies=[Depends(verify_csrf)])
async def save(request: Request, db: AsyncSession = Depends(get_db),
               current_user: User = Depends(get_current_user)):
    _guard(current_user)
    form = await request.form()
    changed = await W.save_texts(db, {k: str(form.get(k) or "") for k in W.DEFAULTS if k in form},
                                 current_user.username)
    if changed:
        from services.audit_engine import audit
        await audit(db, "WHITELABEL_SAVED", user=current_user, table_name="app_settings", record_id="white-label",
                    old_value={k: o for k, (o, _n) in changed.items()},
                    new_value={k: n for k, (_o, n) in changed.items()}, request=request)
        await db.commit()
        W.forget_cache()
        await W.load(db)
    msg = f"Saved {len(changed)} change(s)." if changed else "Nothing changed."
    return RedirectResponse(f"{PAGE}?msg={quote(msg)}", status_code=302)


@router.post(PAGE + "/image", dependencies=[Depends(verify_csrf)])
async def image(request: Request, kind: str = Form(...), remove: str = Form(""),
                file: UploadFile = File(None), db: AsyncSession = Depends(get_db),
                current_user: User = Depends(get_current_user)):
    _guard(current_user)
    if kind not in W.IMAGE_KEYS:
        raise HTTPException(status_code=404)
    from services.audit_engine import audit
    label = next(lab for k, lab, _h in W.IMAGES if k == kind)
    if remove == "1":
        await W.clear_image(db, kind, current_user.username)
        await audit(db, "WHITELABEL_IMAGE_RESET", user=current_user, table_name="app_settings",
                    record_id=("wl_" + kind)[:50], request=request)
        await db.commit()
        W.forget_cache()
        await W.load(db)
        return RedirectResponse(f"{PAGE}?msg={quote(label + ': back to the built-in image.')}#logos", status_code=302)
    if file is None or not getattr(file, "filename", ""):
        return RedirectResponse(f"{PAGE}?err={quote('Choose an image first.')}#logos", status_code=302)
    from utils.uploads import UploadRejected, read_upload
    try:
        data = await read_upload(file, max_bytes=W.MAX_BYTES, allowed_exts=(".png", ".jpg", ".jpeg", ".webp"), label=label)
    except UploadRejected as exc:
        return RedirectResponse(f"{PAGE}?err={quote(str(exc))}#logos", status_code=302)
    why = W.image_problem(kind, data, file.filename)
    if why:
        return RedirectResponse(f"{PAGE}?err={quote(label + ': ' + why)}#logos", status_code=302)
    rel = await W.save_image(db, kind, data, current_user.username)
    await audit(db, "WHITELABEL_IMAGE_SAVED", user=current_user, table_name="app_settings",
                record_id=("wl_" + kind)[:50], new_value={"file": rel, "bytes": len(data)}, request=request)
    await db.commit()
    W.forget_cache()
    await W.load(db)
    return RedirectResponse(f"{PAGE}?msg={quote(label + ' saved.')}#logos", status_code=302)


@router.get("/app-manifest.json", include_in_schema=False)
async def app_manifest():
    """The installable app's details, built from the White-label settings
    (public: the login screen links it). Same id / start_url as the static
    file, so an installed app stays the same app."""
    import json, os
    from fastapi.responses import Response
    from config import BASE_DIR
    with open(os.path.join(BASE_DIR, "static", "app", "manifest.json"), encoding="utf-8") as fh:
        m = json.load(fh)
    c = W.current()
    m["name"], m["short_name"] = c["app_name"], c["app_short_name"]
    if not W.is_default():
        m["description"] = f"{c['app_name']} — devices, repairs, deals and sales in one app."
    if c.get("app_icon_url") == W.NEUTRAL_IMAGES["app_icon"]:
        m["icons"] = [{"src": f"/static/app/neutral-{n}.png", "sizes": f"{n}x{n}", "type": "image/png", **({"purpose": "maskable"} if mk else {})}
                      for n in (192, 512) for mk in (False, True)]
    elif c.get("app_icon_url"):
        m["icons"] = [{"src": c["app_icon_url"], "sizes": s_, "type": "image/png", **({"purpose": "maskable"} if mk else {})}
                      for s_ in ("192x192", "512x512") for mk in (False, True)]
    return Response(json.dumps(m), media_type="application/manifest+json",
                    headers={"Cache-Control": "no-cache"})


@router.get("/partner-app-manifest.json", include_in_schema=False)
async def partner_manifest():
    """Trade Partner portal's installable-app details from the White-label
    settings (public, like the one above). Same id / start_url as the static file."""
    import json, os
    from fastapi.responses import Response
    from config import BASE_DIR
    with open(os.path.join(BASE_DIR, "static", "partner", "manifest.json"), encoding="utf-8") as fh:
        m = json.load(fh)
    c = W.current()
    if not W.is_default():
        m["name"], m["short_name"] = W.text(m["name"]), W.text(m["short_name"])
    if c.get("app_icon_url") == W.NEUTRAL_IMAGES["app_icon"]:
        m["icons"] = [{"src": f"/static/app/neutral-{n}.png", "sizes": f"{n}x{n}", "type": "image/png", **({"purpose": "maskable"} if mk else {})}
                      for n in (192, 512) for mk in (False, True)]
    elif c.get("app_icon_url"):
        m["icons"] = [{"src": c["app_icon_url"], "sizes": s_, "type": "image/png", **({"purpose": "maskable"} if mk else {})}
                      for s_ in ("192x192", "512x512") for mk in (False, True)]
    return Response(json.dumps(m), media_type="application/manifest+json",
                    headers={"Cache-Control": "no-cache"})


@router.get("/brand/asset/{kind}")
async def brand_asset(kind: str, db: AsyncSession = Depends(get_db)):
    """Only the four saved brand images; nothing else under uploads/ is reachable here."""
    found = await W.image_file(db, kind)
    if not found:
        raise HTTPException(status_code=404)
    return FileResponse(found[0], media_type=found[1], headers={"Cache-Control": "public, max-age=3600"})
