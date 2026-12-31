"""
ARQ worker process definition. Run with:

    arq backend.workers.arq_worker.WorkerSettings

This runs in a SEPARATE OS process from the FastAPI server. If it is killed
(crash, PC restart), the jobs it was running are noticed within a minute of
the next start - their run lock has expired - and continue by themselves.
"Done" is only ever set for results already on disk, so nothing is lost.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone

from arq import cron
from arq.connections import RedisSettings
from redis.asyncio import Redis
from sqlalchemy import select

from backend.config import get_settings
from backend.core.job_control import run_lock_key
from backend.core.job_engine import JobEngine, project_lock_id
from backend.core.usage_tracker import enable_usage_capture
from backend.db.database import SessionLocal, init_db
from backend.db.models import Job

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("arq_worker")

# A job that keeps killing the worker must not be restarted forever.
MAX_AUTO_RESUMES_PER_DAY = 5
_QUEUED_TOO_LONG = timedelta(minutes=2)


async def process_job(ctx: dict, job_id: str) -> None:
    """The single ARQ task function: runs a job end-to-end."""
    logger.info("Starting job %s", job_id)
    await JobEngine(SessionLocal, ctx["redis_state"], concurrency=20).run(job_id)
    logger.info("Finished job %s", job_id)


async def recover_jobs(ctx: dict) -> None:
    """Runs every minute. A job that should be running but that no live
    process holds the lock of was interrupted: put it back in the queue.
    Same for a job that has been waiting although nothing is in its way (its
    queue entry was lost, e.g. in a Redis restart)."""
    redis: Redis = ctx["redis_state"]
    async with SessionLocal() as session:
        jobs = (await session.execute(select(Job).where(Job.status.in_(("RUNNING", "QUEUED", "PENDING"))))).scalars().all()
        for job in jobs:
            if await redis.exists(run_lock_key(job.id)) or await redis.exists(run_lock_key(project_lock_id(job.project_id))):
                continue
            if job.status != "RUNNING":
                changed = job.updated_at.replace(tzinfo=timezone.utc) if job.updated_at.tzinfo is None else job.updated_at
                if datetime.now(timezone.utc) - changed < _QUEUED_TOO_LONG:
                    continue
            key = f"auto_resumes:{job.id}"
            attempts = await redis.incr(key)
            await redis.expire(key, 86400)
            if attempts > MAX_AUTO_RESUMES_PER_DAY:
                job.status = "FAILED"
                job.error_message = "Processing was interrupted several times today. Press Resume to continue."
                job.finished_at = datetime.now(timezone.utc)
                await session.commit()
                logger.error("Job %s was interrupted %d times today; giving up until resumed", job.id, attempts - 1)
                continue
            job.status = "QUEUED"
            job.updated_at = datetime.now(timezone.utc)
            await session.commit()
            await ctx["redis"].enqueue_job("process_job", job.id, _job_id=f"job_{job.id}_{time.time_ns()}")
            logger.warning("Job %s was interrupted; continuing it (attempt %d today)", job.id, attempts)


async def startup(ctx: dict) -> None:
    await init_db()
    enable_usage_capture()
    # ctx["redis"] stays arq's own connection (it can enqueue jobs).
    ctx["redis_state"] = Redis.from_url(get_settings().REDIS_URL, decode_responses=False)
    logger.info("ARQ worker started")


async def shutdown(ctx: dict) -> None:
    redis: Redis | None = ctx.get("redis_state")
    if redis is not None:
        await redis.aclose()
    logger.info("ARQ worker shut down")


class WorkerSettings:
    functions = [process_job]
    cron_jobs = [cron(recover_jobs, second=0, run_at_startup=True, unique=True, max_tries=1)]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().REDIS_URL)
    max_jobs = 10          # up to 10 jobs (projects) processed concurrently
    job_timeout = 30 * 86400  # 30 days - a 6-lakh-company job on free-tier keys can run for days
    max_tries = 3
    keep_result = 3600
