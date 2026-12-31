from __future__ import annotations

import asyncio
import json
from typing import Literal

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from redis.asyncio import Redis
from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.jwt_verify import AuthenticatedUser, get_current_user
from backend.core.csv_import import ColumnChoice, CsvProblem, read_companies
from backend.core.job_engine import status_counts
from backend.core.models import DESCRIPTION_MODE
from backend.db.database import get_session
from backend.db.models import CompanyInput, Job, Project
from backend.dependencies import redis_dependency
from backend.routers.jobs import project_guard
from backend.storage.parquet_writer import clear_project_products, delete_project_files
from backend.routers.utc_time import UtcTime

router = APIRouter(prefix="/api/projects", tags=["projects"])

MAX_UPLOAD_BYTES = 500 * 1024 * 1024
INSERT_CHUNK = 5_000


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    description: str | None
    mode: str
    total_companies: int
    created_at: UtcTime
    updated_at: UtcTime
    latest_job_status: str | None = None
    # Companies per status (pending/done/needs_source/failed); one project only.
    counts: dict[str, int] | None = None


class CreateProjectRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    # "description" = Description Finder project (descriptions only). Every
    # other value is a legacy name for the full roles + products analysis.
    mode: Literal["classification", "generation", "both", "description"] = "both"

    @field_validator("name", mode="before")
    @classmethod
    def _trim(cls, v):
        return " ".join(v.split()) if isinstance(v, str) else v


@router.get("", response_model=list[ProjectOut])
async def list_projects(
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    result = await session.execute(
        select(Project).where(Project.user_id == user.id).order_by(Project.updated_at.desc())
    )
    projects = result.scalars().all()

    out = []
    for p in projects:
        job_result = await session.execute(
            select(Job).where(Job.project_id == p.id).order_by(Job.created_at.desc()).limit(1)
        )
        latest_job = job_result.scalars().first()
        item = ProjectOut.model_validate(p)
        item.latest_job_status = latest_job.status if latest_job else None
        out.append(item)
    return out


@router.post("", response_model=ProjectOut)
async def create_project(
    body: CreateProjectRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    project = Project(user_id=user.id, name=body.name, description=body.description, mode=body.mode)
    session.add(project)
    await session.commit()
    await session.refresh(project)
    return ProjectOut.model_validate(project)


@router.get("/{project_id}", response_model=ProjectOut)
async def get_project(
    project_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    project = await _get_owned_project(session, project_id, user.id)
    out = ProjectOut.model_validate(project)
    out.counts = await status_counts(session, project_id)
    return out


@router.delete("/{project_id}")
async def delete_project(
    project_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(redis_dependency),
):
    project = await _get_owned_project(session, project_id, user.id)
    async with project_guard(redis, session, project.id, "delete the project"):
        await session.execute(delete(Project).where(Project.id == project.id))
        await session.commit()
        await asyncio.to_thread(delete_project_files, project_id)
    return {"status": "deleted"}


class ColumnsIn(BaseModel):
    native_id: str
    company_name: str
    url: str | None = None
    location: list[str] = []


class UploadCsvResponse(BaseModel):
    saved: bool  # False: only a preview, nothing was changed
    columns: list[str]  # every column of the file
    chosen: dict[str, str | list[str] | None]
    total_rows: int
    with_website: int
    with_email_website: int  # no website, but one can be tried from the e-mail
    skipped: int
    problems: list[dict]
    duplicate_ids: int
    unusable_websites: int
    emails_removed: int
    preview: list[dict]


@router.post("/{project_id}/upload-csv", response_model=UploadCsvResponse)
async def upload_csv(
    project_id: str,
    file: UploadFile,
    columns: str | None = Form(default=None),  # JSON of ColumnsIn; none = detect them
    preview: bool = Form(default=False),
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(redis_dependency),
):
    """With preview=true: only reports what would be imported, so the user can
    check the columns first. Otherwise replaces the project's companies (and
    its results, which belong to the old list)."""
    project = await _get_owned_project(session, project_id, user.id)
    if file.size and file.size > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "The file is larger than 500 MB. Please split it.")
    choice = None
    if columns:
        try:
            choice = ColumnChoice(**ColumnsIn.model_validate(json.loads(columns)).model_dump())
        except (ValueError, ValidationError):
            raise HTTPException(400, "Please choose the Lead ID column and the company name column.") from None

    raw = await file.read()
    try:
        result = await asyncio.to_thread(read_companies, raw, choice)
    except CsvProblem as exc:
        raise HTTPException(400, str(exc)) from None
    del raw

    if not preview:
        if not result.chosen.native_id or not result.chosen.company_name:
            raise HTTPException(400, "Please choose the Lead ID column and the company name column.")
        if not result.rows:
            raise HTTPException(400, "No usable company was found in the file. Nothing was changed.")
        async with project_guard(redis, session, project.id, "upload a new file"):
            await session.execute(delete(CompanyInput).where(CompanyInput.project_id == project.id))
            # Bulk INSERT in chunks: one ORM object per row would take minutes
            # and gigabytes at 6 lakh rows.
            for start in range(0, len(result.rows), INSERT_CHUNK):
                chunk = result.rows[start : start + INSERT_CHUNK]
                await session.execute(
                    insert(CompanyInput),
                    [{"project_id": project.id, "row_index": start + i, **row} for i, row in enumerate(chunk)],
                )
            project.total_companies = len(result.rows)
            await session.commit()
            # Only after the new list is safely stored.
            await asyncio.to_thread(clear_project_products, project.id)

    return UploadCsvResponse(
        saved=not preview,
        columns=result.columns,
        chosen={
            "native_id": result.chosen.native_id, "company_name": result.chosen.company_name,
            "url": result.chosen.url, "location": result.chosen.location,
        },
        total_rows=len(result.rows),
        with_website=sum(1 for r in result.rows if r["url"]),
        with_email_website=sum(1 for r in result.rows if not r["url"] and r["alt_url"]),
        skipped=result.skipped,
        problems=result.problems,
        duplicate_ids=result.duplicate_ids,
        unusable_websites=result.unusable_websites,
        emails_removed=result.emails_removed,
        preview=result.rows[:5],
    )


async def _get_owned_project(session: AsyncSession, project_id: str, user_id: str) -> Project:
    project = await session.get(Project, project_id)
    if project is None or project.user_id != user_id:
        raise HTTPException(404, "Project not found")
    return project
