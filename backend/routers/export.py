from __future__ import annotations

import asyncio
import re
import secrets
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.jwt_verify import AuthenticatedUser, get_current_user
from backend.auth.tickets import create_ticket, read_ticket
from backend.config import DATA_DIR
from backend.db.database import get_session
from backend.db.models import Project
from backend.dependencies import redis_dependency
from backend.storage.duckdb_queries import export_project, get_stats

router = APIRouter(prefix="/api/export", tags=["export"])

EXPORT_DIR = DATA_DIR / "exports"
KEEP_EXPORT_SECONDS = 3600
# Big exports use a lot of memory and disk; more than this wait in line.
_slots = asyncio.Semaphore(2)

_FILE_LABEL = {"entities": "entities_and_roles", "products": "products", "descriptions": "descriptions"}


class ExportReady(BaseModel):
    download_path: str
    filename: str
    size_bytes: int


def delete_old_exports(max_age_seconds: float = KEEP_EXPORT_SECONDS) -> None:
    if not EXPORT_DIR.is_dir():
        return
    for path in EXPORT_DIR.iterdir():
        try:
            if time.time() - path.stat().st_mtime > max_age_seconds:
                path.unlink()
        except OSError:
            pass  # still being downloaded; the next export tries again


async def _owned_project(project_id: str, user: AuthenticatedUser, session: AsyncSession) -> Project:
    project = await session.get(Project, project_id)
    if project is None or project.user_id != user.id:
        raise HTTPException(404, "Project not found")
    return project


@router.post("/{project_id}", response_model=ExportReady)
async def prepare_export(
    project_id: str,
    fmt: Literal["csv", "json"] = Query(default="csv"),
    kind: Literal["entities", "products", "descriptions"] = Query(default="products"),
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(redis_dependency),
):
    """Builds the file (in a thread, so the app stays usable) and returns a
    download link that works for one hour."""
    project = await _owned_project(project_id, user, session)
    safe_name = re.sub(r"[^\w-]+", "_", project.name).strip("_")[:80] or "project"
    filename = f"{safe_name}_{_FILE_LABEL[kind]}.{fmt}"
    stored = f"{secrets.token_hex(16)}.{fmt}"
    async with _slots:
        await asyncio.to_thread(delete_old_exports)
        path = await asyncio.to_thread(export_project, project_id, str(EXPORT_DIR / stored), fmt, kind)
    ticket = await create_ticket(redis, "download", f"{stored}|{filename}", KEEP_EXPORT_SECONDS)
    return ExportReady(download_path=f"/api/export/download/{ticket}", filename=filename, size_bytes=path.stat().st_size)


@router.get("/download/{ticket}")
async def download_export(ticket: str, redis: Redis = Depends(redis_dependency)):
    value = await read_ticket(redis, "download", ticket)
    stored, _, filename = (value or "").partition("|")
    path = EXPORT_DIR / stored
    if not stored or not path.is_file():
        raise HTTPException(404, "This download link has expired. Please export again.")
    return FileResponse(
        path, media_type="text/csv; charset=utf-8" if stored.endswith(".csv") else "application/json", filename=filename
    )


@router.get("/{project_id}/stats")
async def project_stats(
    project_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    await _owned_project(project_id, user, session)
    return await asyncio.to_thread(get_stats, project_id)
