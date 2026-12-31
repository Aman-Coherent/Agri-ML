from __future__ import annotations

import asyncio
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.jwt_verify import AuthenticatedUser, get_current_user
from backend.core.description_writer import basic_description, clean_location, tidy_description
from backend.core.models import roles_label
from backend.db.database import get_session
from backend.db.models import CompanyInput, Project
from backend.storage.duckdb_queries import get_products_for_company

router = APIRouter(prefix="/api/companies", tags=["companies"])


class CompanyOut(BaseModel):
    id: str
    row_index: int
    native_id: str | None
    company_name: str
    location: str | None
    url: str | None
    status: str
    url_read_source: str | None
    url_error: str | None
    source_url: str | None
    description: str | None
    display_label: str | None
    confidence_level: str | None
    products_count: int
    error_message: str | None


def _listed_roles_label(roles_json: str | None) -> str | None:
    """Only roles from the user's list. Results from before December 2026 can
    contain others (is_new_role); those are not shown."""
    try:
        roles = json.loads(roles_json or "[]")
    except ValueError:
        return None
    return roles_label([(r["entity"], r["role"]) for r in roles if r.get("role_id") and not r.get("is_new_role")]) or None


def _out(c: CompanyInput) -> CompanyOut:
    """Applies today's rules to results from before December 2026 as well: a
    company without a source shows no roles and no guessed description."""
    processed, no_source = c.status in ("done", "needs_source"), c.status == "needs_source"
    description = None
    if processed:
        description = ("" if no_source else tidy_description(c.description)) or basic_description(c.company_name, c.location)
    return CompanyOut(
        id=c.id, row_index=c.row_index, native_id=c.native_id, company_name=c.company_name,
        location=clean_location(c.location), url=c.url, status=c.status, url_read_source=c.url_read_source,
        url_error=c.url_error, source_url=c.source_url, description=description,
        display_label=_listed_roles_label(c.roles_json) if c.status == "done" else None,
        confidence_level=c.confidence_level, products_count=c.proven_count or 0, error_message=c.error_message,
    )


class CompanyPage(BaseModel):
    companies: list[CompanyOut]
    next_cursor: str | None
    total: int


PAGE_SIZE_DEFAULT = 50
PAGE_SIZE_MAX = 200


@router.get("", response_model=CompanyPage)
async def list_companies(
    project_id: str,
    cursor: int | None = None,
    limit: int = Query(default=PAGE_SIZE_DEFAULT, ge=1, le=PAGE_SIZE_MAX),
    status_filter: Literal["pending", "done", "needs_source", "failed", "no_products"] | None = Query(default=None, alias="status"),
    search: str | None = Query(default=None, max_length=200),
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """`search`: part of a company name, or a Lead ID."""
    project = await session.get(Project, project_id)
    if project is None or project.user_id != user.id:
        raise HTTPException(404, "Project not found")

    conditions = [CompanyInput.project_id == project_id]
    if status_filter == "no_products":
        conditions += [CompanyInput.status == "done", CompanyInput.proven_count == 0]
    elif status_filter:
        conditions.append(CompanyInput.status == status_filter)
    if search and (term := search.strip()):
        conditions.append(
            or_(CompanyInput.company_name.icontains(term, autoescape=True), CompanyInput.native_id == term)
        )

    # Keyset (cursor) pagination on row_index — O(1) at any scroll depth,
    # unlike OFFSET which degrades linearly with depth.
    page = [*conditions, CompanyInput.row_index > cursor] if cursor is not None else conditions
    rows = (
        await session.execute(select(CompanyInput).where(*page).order_by(CompanyInput.row_index).limit(limit + 1))
    ).scalars().all()
    total = (await session.execute(select(func.count()).select_from(CompanyInput).where(*conditions))).scalar_one()
    return CompanyPage(
        companies=[_out(c) for c in rows[:limit]],
        next_cursor=str(rows[limit - 1].row_index) if len(rows) > limit else None,
        total=total,
    )


@router.get("/{company_id}/products")
async def get_company_products(
    company_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    company = await session.get(CompanyInput, company_id)
    if company is None:
        raise HTTPException(404, "Company not found")
    project = await session.get(Project, company.project_id)
    if project is None or project.user_id != user.id:
        raise HTTPException(404, "Company not found")

    products = [] if company.status == "needs_source" else await asyncio.to_thread(
        get_products_for_company, project.id, company_id
    )
    return {"company_id": company_id, "products": products}
