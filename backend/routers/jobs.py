from __future__ import annotations

import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Literal

from arq import ArqRedis
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.jwt_verify import AuthenticatedUser, get_current_user
from backend.core.job_control import request_cancel, request_pause, request_resume, run_lock_key
from backend.core.job_engine import job_note_key, status_counts
from backend.core.user_keys import ensure_required_keys
from backend.db.database import get_session
from backend.db.models import CompanyInput, Job, Project
from backend.dependencies import arq_dependency, redis_dependency
from backend.routers.utc_time import UtcTime

router = APIRouter(prefix="/api/jobs", tags=["jobs"])

ACTIVE_STATUSES = ("PENDING", "QUEUED", "RUNNING")


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    project_id: str
    status: str
    mode: str
    concurrency: int
    total: int
    done: int
    failed: int
    needs_source: int | None
    error_message: str | None
    note: str | None = None  # why a running job is waiting right now
    started_at: UtcTime | None
    finished_at: UtcTime | None
    created_at: UtcTime


class CreateJobRequest(BaseModel):
    project_id: str
    concurrency: int = 20
    # "pending":      everything not processed yet, plus what failed before
    # "failed":       only what failed before
    # "needs_source": look again for a source for companies without one
    what: Literal["pending", "failed", "needs_source"] = "pending"


async def active_job(session: AsyncSession, project_id: str) -> Job | None:
    result = await session.execute(
        select(Job).where(Job.project_id == project_id, Job.status.in_(ACTIVE_STATUSES)).limit(1)
    )
    return result.scalars().first()


@asynccontextmanager
async def project_guard(redis: Redis, session: AsyncSession, project_id: str, doing: str):
    """For anything that must not overlap with a running job (or with a
    second click a moment later): start, resume, upload, delete."""
    key = f"project_guard:{project_id}"
    if not await redis.set(key, "1", nx=True, ex=300):
        raise HTTPException(409, "Another action on this project is still in progress. Please wait a moment.")
    try:
        if await active_job(session, project_id):
            raise HTTPException(409, f"This project is being processed right now. Stop the job first, then {doing}.")
        yield
    finally:
        await redis.delete(key)


async def _enqueue(session: AsyncSession, redis: Redis, arq_pool: ArqRedis, job: Job) -> None:
    await request_resume(redis, job.id)
    job.status = "QUEUED"
    job.error_message = None
    await session.commit()
    # A fresh queue id every time: arq ignores an id it has seen before.
    await arq_pool.enqueue_job("process_job", job.id, _job_id=f"job_{job.id}_{time.time_ns()}")


@router.post("", response_model=JobOut)
async def create_and_start_job(
    body: CreateJobRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(redis_dependency),
    arq_pool: ArqRedis = Depends(arq_dependency),
):
    project = await session.get(Project, body.project_id)
    if project is None or project.user_id != user.id:
        raise HTTPException(404, "Project not found")
    await ensure_required_keys(session, user.id, project.mode)

    async with project_guard(redis, session, project.id, "start a new run"):
        counts = await status_counts(session, project.id)
        if not counts:
            raise HTTPException(400, "Upload a CSV of companies before starting a job")
        again = {"pending": ("failed",), "failed": ("failed",), "needs_source": ("needs_source",)}[body.what]
        if body.what != "pending" and not counts.get(body.what):
            raise HTTPException(400, "There are no companies left to process again.")
        await session.execute(
            update(CompanyInput)
            .where(CompanyInput.project_id == project.id, CompanyInput.status.in_(again))
            .values(status="pending", error_message=None)
        )
        # A paused run is replaced by this one (it continues with the same
        # companies), so it can't be resumed next to it later.
        await session.execute(
            update(Job).where(Job.project_id == project.id, Job.status == "PAUSED").values(status="CANCELLED")
        )
        counts = await status_counts(session, project.id)
        job = Job(
            project_id=project.id, user_id=user.id, status="PENDING", mode=project.mode,
            concurrency=max(1, min(body.concurrency, 200)), total=sum(counts.values()),
            # Already finished in earlier runs, so the progress bar starts
            # where the project really is.
            done=counts.get("done", 0), failed=counts.get("failed", 0), needs_source=counts.get("needs_source", 0),
        )
        session.add(job)
        await session.flush()
        await _enqueue(session, redis, arq_pool, job)
    return JobOut.model_validate(job)


@router.get("/{job_id}", response_model=JobOut)
async def get_job(
    job_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(redis_dependency),
):
    return await _with_note(redis, await _get_owned_job(session, job_id, user.id))


@router.get("/project/{project_id}", response_model=list[JobOut])
async def list_jobs_for_project(
    project_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(redis_dependency),
):
    result = await session.execute(
        select(Job).where(Job.project_id == project_id, Job.user_id == user.id).order_by(Job.created_at.desc())
    )
    return [await _with_note(redis, j) for j in result.scalars().all()]


@router.post("/{job_id}/pause")
async def pause_job(
    job_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(redis_dependency),
):
    job = await _get_owned_job(session, job_id, user.id)
    if job.status != "RUNNING":
        raise HTTPException(400, f"Cannot pause a job in status {job.status}")
    await request_pause(redis, job_id)
    if not await redis.exists(run_lock_key(job_id)):  # nothing is running it any more
        job.status = "PAUSED"
        await session.commit()
    return {"status": "pause_requested"}


@router.post("/{job_id}/resume")
async def resume_job(
    job_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(redis_dependency),
    arq_pool: ArqRedis = Depends(arq_dependency),
):
    job = await _get_owned_job(session, job_id, user.id)
    if job.status not in ("PAUSED", "FAILED", "CANCELLED"):
        raise HTTPException(400, f"Cannot resume a job in status {job.status}")
    await ensure_required_keys(session, user.id, job.mode)
    async with project_guard(redis, session, job.project_id, "resume"):
        await _enqueue(session, redis, arq_pool, job)
    return {"status": "resumed"}


@router.post("/{job_id}/cancel")
async def cancel_job(
    job_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(redis_dependency),
):
    job = await _get_owned_job(session, job_id, user.id)
    if job.status not in (*ACTIVE_STATUSES, "PAUSED"):
        raise HTTPException(400, f"Cannot stop a job in status {job.status}")
    await request_cancel(redis, job_id)
    # A live worker sees the request within a second and finishes cleanly.
    # With no worker holding the lock there is nobody to do that, so the job
    # is closed right here.
    if not await redis.exists(run_lock_key(job_id)):
        job.status = "CANCELLED"
        job.finished_at = datetime.now(timezone.utc)
        await session.commit()
    return {"status": "cancel_requested"}


async def _with_note(redis: Redis, job: Job) -> JobOut:
    out = JobOut.model_validate(job)
    if job.status == "RUNNING" and (note := await redis.get(job_note_key(job.id))):
        out.note = note.decode() if isinstance(note, bytes) else note
    return out


async def _get_owned_job(session: AsyncSession, job_id: str, user_id: str) -> Job:
    job = await session.get(Job, job_id)
    if job is None or job.user_id != user_id:
        raise HTTPException(404, "Job not found")
    return job
