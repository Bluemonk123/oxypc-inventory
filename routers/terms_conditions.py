"""Terms & Conditions (Policies) admin.

Policy per document (2026-12-10, Pankaj): one policy for each printed document
type (DOC_POLICY_TYPES). When it is Active, that document prints an extra page
with the policy — doc_policy() below, called by each print route. The older
payment / delivery / disclaimer policies are kept but no longer printed."""
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from templates_config import templates
from database import get_db
from models.user import User, UserRole
from models.terms import TermsCondition, TERM_TYPES, TERM_TYPE_LABELS, DOC_POLICY_TYPES, DOC_POLICY_LABELS
from auth.dependencies import require_roles, verify_csrf

router = APIRouter(prefix="/admin/terms-conditions", tags=["terms_conditions"],
                   dependencies=[Depends(verify_csrf)])
admin_only = require_roles(UserRole.admin)


async def get_active_terms(db: AsyncSession, term_type: str) -> list[TermsCondition]:
    """All active policies of a type, ordered — used when generating PO documents."""
    return (await db.execute(
        select(TermsCondition)
        .where(TermsCondition.term_type == term_type, TermsCondition.is_active == True)
        .order_by(TermsCondition.display_order, TermsCondition.created_at)
    )).scalars().all()


async def doc_policy(db: AsyncSession, doc_type: str):
    """The Active policy for a document type, or None (no extra page). Never raises."""
    try:
        return (await db.execute(
            select(TermsCondition)
            .where(TermsCondition.term_type == doc_type, TermsCondition.is_active == True)  # noqa: E712
            .order_by(TermsCondition.updated_at.desc())
        )).scalars().first()
    except Exception:
        return None


@router.get("", response_class=HTMLResponse)
async def list_terms(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    rows = (await db.execute(
        select(TermsCondition).order_by(
            TermsCondition.term_type, TermsCondition.display_order, TermsCondition.created_at
        )
    )).scalars().all()
    grouped: dict = {t: [] for t, _ in TERM_TYPES}
    doc_rows: dict = {}
    for r in rows:
        if r.term_type in DOC_POLICY_LABELS:
            doc_rows.setdefault(r.term_type, r)   # one per document
        else:
            grouped.setdefault(r.term_type, []).append(r)
    return templates.TemplateResponse("admin/terms_conditions.html", {
        "request": request, "current_user": current_user,
        "grouped": grouped, "term_types": TERM_TYPES, "term_labels": TERM_TYPE_LABELS,
        "doc_types": DOC_POLICY_TYPES, "doc_rows": doc_rows,
        "legacy_count": sum(len(v) for v in grouped.values()),
        "success": request.query_params.get("success"),
        "error": request.query_params.get("error"),
    })


@router.post("/add")
async def add_term(
    request: Request,
    term_type: str = Form(...),
    title: str = Form(...),
    content: str = Form(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    if term_type not in DOC_POLICY_LABELS:   # new policies are per document (2026-12-10)
        return RedirectResponse(url="/admin/terms-conditions?error=Invalid+document+type", status_code=302)
    if not title.strip() or not content.strip():
        return RedirectResponse(url="/admin/terms-conditions?error=Title+and+content+required", status_code=302)
    if (await db.execute(select(TermsCondition.id).where(TermsCondition.term_type == term_type))).first():
        return RedirectResponse(url="/admin/terms-conditions?error=This+document+already+has+a+policy+%E2%80%94+edit+it",
                                status_code=302)
    db.add(TermsCondition(
        term_type=term_type, title=title.strip(), content=content.strip(),
        is_active=False, created_by=current_user.username,   # starts Off; Enable adds the page
    ))
    await db.commit()
    return RedirectResponse(url="/admin/terms-conditions?success=Policy+added", status_code=302)


@router.post("/{term_id}/edit")
async def edit_term(
    term_id: str,
    title: str = Form(...),
    content: str = Form(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    row = (await db.execute(select(TermsCondition).where(TermsCondition.id == term_id))).scalar_one_or_none()
    if row:
        row.title = title.strip()
        row.content = content.strip()
        await db.commit()
    return RedirectResponse(url="/admin/terms-conditions?success=Policy+updated", status_code=302)


@router.post("/{term_id}/toggle")
async def toggle_term(
    term_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    row = (await db.execute(select(TermsCondition).where(TermsCondition.id == term_id))).scalar_one_or_none()
    if row:
        row.is_active = not row.is_active
        await db.commit()
    return RedirectResponse(url="/admin/terms-conditions?success=Status+updated", status_code=302)


@router.post("/{term_id}/delete")
async def delete_term(
    term_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(admin_only),
):
    row = (await db.execute(select(TermsCondition).where(TermsCondition.id == term_id))).scalar_one_or_none()
    if row:
        from services.audit_engine import audit
        await audit(db, action="POLICY_DELETED", user=current_user, table_name="terms_conditions",
                    record_id=str(row.id), old_value={"type": row.term_type, "title": row.title, "content": row.content})
        await db.delete(row)
        await db.commit()
    return RedirectResponse(url="/admin/terms-conditions?success=Policy+deleted", status_code=302)
