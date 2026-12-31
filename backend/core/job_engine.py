"""
Runs one job to completion: a bounded pool of workers processes companies,
and ONE saver writes their results.

How results are kept safe: finished companies wait in a small buffer; the
saver first writes them to disk (Parquet) and only then marks them in the
database, a batch at a time. So "done" always means "saved". If the PC or the
worker dies, at most the last few seconds of work are unmarked - those
companies are still "pending" and are simply processed again.

Companies whose web search found every free slot busy are put aside and
looked at again while the rest of the job runs, instead of being given up.

Pause/stop are Redis flags (the website and the worker are different
processes); progress events go out over Redis pub/sub.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone

from redis.asyncio import Redis
from sqlalchemy import bindparam, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.core.ai_capacity import NoUsableKeys
from backend.core.connection import Connection
from backend.core.job_control import (
    acquire_run_lock,
    get_control,
    heartbeat_run_lock,
    release_run_lock,
    request_resume,
)
from backend.core.llm_router import (
    DESCRIPTION_PROMPT_CACHE_KEY,
    MISTRAL_PROMPT_CACHE_KEY,
    build_router,
    close_router,
    pick_groq_search_keys,
    pick_jina_key,
)
from backend.core.models import DESCRIPTION_MODE, CompanyResult, SSEEvent, SSEEventType
from backend.core.pipeline import process_company
from backend.core.url_reader import GroqSearchPool
from backend.core.user_keys import load_user_keys
from backend.db.models import CompanyInput, Job, UserApiKey
from backend.storage.duckdb_queries import saved_company_ids
from backend.storage.parquet_writer import ParquetBatchWriter
from backend.workers.sse_publisher import publish_event

logger = logging.getLogger("job_engine")

SAVE_EVERY_COMPANIES = 100
SAVE_EVERY_SECONDS = 15.0
# Once only web searches are left: stop when no free search slot comes back
# within this time (the day's free quota is used up).
SEARCH_PATIENCE_SECONDS = 90.0


def job_note_key(job_id: str) -> str:
    """Why a running job is waiting right now (missing = it isn't)."""
    return f"job_note:{job_id}"


def project_lock_id(project_id: str) -> str:
    """One run at a time per PROJECT (the job has its own lock too)."""
    return f"project-{project_id}"


async def status_counts(session: AsyncSession, project_id: str) -> dict[str, int]:
    rows = await session.execute(
        select(CompanyInput.status, func.count()).where(CompanyInput.project_id == project_id).group_by(CompanyInput.status)
    )
    return dict(rows.all())


@dataclass
class _Run:
    """State of one running job."""

    job_id: str
    project_id: str
    mode: str
    total: int
    done: int
    failed: int
    needs_source: int
    stop: str | None = None  # "cancel" | "pause"
    main_finished: bool = False
    buffer: list[CompanyResult] = field(default_factory=list)
    buffered_since: float = 0.0
    for_search: deque = field(default_factory=deque)


class JobEngine:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession], redis: Redis, concurrency: int = 20):
        self.session_factory = session_factory
        self.redis = redis
        self.concurrency = concurrency

    async def _publish(self, job_id: str, event_type: SSEEventType, data: dict) -> None:
        """Live display only: a hiccup here must never hurt the job."""
        try:
            await publish_event(self.redis, SSEEvent(event=event_type, job_id=job_id, data=data))
        except Exception:  # noqa: BLE001
            logger.warning("Could not publish a progress event for job %s", job_id, exc_info=True)

    async def run(self, job_id: str) -> None:
        async with self.session_factory() as session:
            job = await session.get(Job, job_id)
            project_id = job.project_id if job else None
        if project_id is None:
            logger.error("Job %s not found", job_id)
            return

        locks: list[tuple[str, str]] = []
        heartbeats: list[asyncio.Task] = []
        try:
            for lock_id in (job_id, project_lock_id(project_id)):
                token = await acquire_run_lock(self.redis, lock_id)
                if token is None:
                    logger.warning("Job %s: %s is already being processed; skipping this start.", job_id, lock_id)
                    return
                locks.append((lock_id, token))
                heartbeats.append(asyncio.create_task(heartbeat_run_lock(self.redis, lock_id, token)))
            try:
                await self._run_locked(job_id)
            except NoUsableKeys as exc:
                logger.error("Job %s stopped: %s", job_id, exc)
                await self._mark_failed(
                    job_id, f"{exc} Add a working key in Settings, then press Resume. Nothing is lost."
                )
            except Exception as exc:
                logger.exception("Job %s crashed", job_id)
                await self._mark_failed(job_id, str(exc) or exc.__class__.__name__)
        finally:
            for task in heartbeats:
                task.cancel()
            await asyncio.gather(*heartbeats, return_exceptions=True)
            for lock_id, token in locks:
                await release_run_lock(self.redis, lock_id, token)

    async def _mark_failed(self, job_id: str, error: str) -> None:
        try:
            async with self.session_factory() as session:
                job = await session.get(Job, job_id)
                if job is None or job.status in ("COMPLETED", "CANCELLED"):
                    return
                job.status = "FAILED"
                job.error_message = error[:2000]
                job.finished_at = datetime.now(timezone.utc)
                await session.commit()
                counts = {"done": job.done, "failed": job.failed, "needs_source": job.needs_source, "total": job.total}
            await self._publish(job_id, SSEEventType.ERROR, {"error": error[:2000], **counts})
        except Exception:
            logger.exception("Failed to persist crash state for job %s", job_id)

    async def _heal_lost_results(self, project_id: str, mode: str) -> None:
        """Companies marked done whose result is not on disk (lost in a crash
        of an older version) go back to pending."""
        saved = await asyncio.to_thread(saved_company_ids, project_id, mode == DESCRIPTION_MODE)
        async with self.session_factory() as session:
            rows = await session.execute(
                select(CompanyInput.id).where(
                    CompanyInput.project_id == project_id, CompanyInput.status.in_(("done", "needs_source"))
                )
            )
            lost = [cid for (cid,) in rows if cid not in saved]
            for start in range(0, len(lost), 500):
                await session.execute(
                    update(CompanyInput).where(CompanyInput.id.in_(lost[start : start + 500])).values(status="pending")
                )
            await session.commit()
        if lost:
            logger.warning("Project %s: %d companies had no saved result; processing them again", project_id, len(lost))

    async def _run_locked(self, job_id: str) -> None:
        async with self.session_factory() as session:
            job = await session.get(Job, job_id)
            # Only a job that is meant to run: a stopped or finished one must
            # not be brought back by a late or repeated queue entry.
            if job.status not in ("PENDING", "QUEUED", "RUNNING"):
                logger.info("Job %s is %s; nothing to run.", job_id, job.status)
                return
            # Stop/Pause pressed while the job was still waiting to start (or
            # just before the worker died).
            if (control := await get_control(self.redis, job_id)) in ("cancel", "pause"):
                job.status = "CANCELLED" if control == "cancel" else "PAUSED"
                job.finished_at = datetime.now(timezone.utc)
                await session.commit()
                return
            await request_resume(self.redis, job_id)
            job.status = "RUNNING"
            job.started_at = datetime.now(timezone.utc)
            await session.commit()
            project_id, mode, user_id = job.project_id, job.mode, job.user_id
            concurrency = job.concurrency or self.concurrency

        await self._heal_lost_results(project_id, mode)

        async with self.session_factory() as session:
            # Only the columns processing needs, as lightweight rows - full
            # ORM objects for a 6-lakh-company project would cost ~1 GB.
            # Companies with a website first: they don't wait for anything.
            companies = (
                await session.execute(
                    select(
                        CompanyInput.id, CompanyInput.native_id, CompanyInput.company_name,
                        CompanyInput.location, CompanyInput.url, CompanyInput.alt_url,
                    )
                    .where(CompanyInput.project_id == project_id, CompanyInput.status == "pending")
                    .order_by(CompanyInput.url.is_(None), CompanyInput.row_index)
                )
            ).all()
            counts = await status_counts(session, project_id)
            user_keys = await load_user_keys(session, user_id)

        run = _Run(
            job_id=job_id, project_id=project_id, mode=mode, total=sum(counts.values()),
            done=counts.get("done", 0), failed=counts.get("failed", 0), needs_source=counts.get("needs_source", 0),
        )
        await self._publish(job_id, SSEEventType.STATUS_CHANGE, {"status": "RUNNING"})

        router = build_router(
            user_keys,
            prompt_cache_key=DESCRIPTION_PROMPT_CACHE_KEY if mode == DESCRIPTION_MODE else MISTRAL_PROMPT_CACHE_KEY,
            prefer_best=mode == DESCRIPTION_MODE,
        )
        # Dynamic attribute (not a real litellm.Router field) so
        # structured_output.generate_structured can record per-key usage
        # without threading a redis handle through every layer.
        router._usage_redis = self.redis
        search_pool = GroqSearchPool(pick_groq_search_keys(user_keys))
        # A search costs as much free quota as analysing two companies. With
        # only Groq keys both come out of the same quota: searches go last.
        search_pool.on_hold = not any(k["provider"] == "mistral" for k in user_keys)
        connection = Connection()
        jina_api_key, jina_key_ref = pick_jina_key(user_keys)
        writer = ParquetBatchWriter(job_id, project_id)
        save_lock = asyncio.Lock()

        async def process(company) -> CompanyResult:
            while True:
                started = time.monotonic()
                result = await process_company(
                    router, self.redis, company.id, company.native_id, company.company_name, company.location,
                    company.url, company.alt_url, search_pool=search_pool,
                    jina_api_key=jina_api_key, jina_key_ref=jina_key_ref, mode=mode,
                )
                # "Nothing found" only counts when the internet was there.
                if result.success and not result.needs_source or await connection.was_up_since(started):
                    return result
                await connection.wait_until_up()

        async def finished(result: CompanyResult) -> None:
            if not run.buffer:
                run.buffered_since = time.monotonic()
            run.buffer.append(result)
            if not result.success:
                run.failed += 1
            elif result.needs_source:
                run.needs_source += 1
            else:
                run.done += 1
            await self._publish_result(run, result)
            # The disk or database is slower than the companies come in.
            while len(run.buffer) >= SAVE_EVERY_COMPANIES * 5 and not run.stop and not saver.done():
                await asyncio.sleep(0.1)

        async def save() -> None:
            async with save_lock:
                batch = list(run.buffer)
                if batch:
                    await self._save_batch(run, writer, batch)
                    del run.buffer[: len(batch)]
                    run.buffered_since = time.monotonic()

        async def saver_loop() -> None:
            while True:
                await asyncio.sleep(0.2)
                if len(run.buffer) >= SAVE_EVERY_COMPANIES or (
                    run.buffer and time.monotonic() - run.buffered_since >= SAVE_EVERY_SECONDS
                ):
                    await save()

        # A fixed pool of workers pulling from one shared iterator, instead of
        # one asyncio.Task per company: at 6 lakh companies, creating every
        # task up front costs gigabytes.
        remaining = iter(companies)

        async def worker() -> None:
            for company in remaining:
                if run.stop:
                    return
                result = await process(company)
                if result.needs_source and result.url_read.search_busy and search_pool:
                    run.for_search.append((company, result))
                else:
                    await finished(result)

        async def search_worker() -> None:
            """Looks again at the companies put aside, as search slots free up."""
            while not run.stop:
                if not run.for_search:
                    if run.main_finished:
                        return
                    await asyncio.sleep(0.5)
                    continue
                wait = search_pool.next_free_in()
                if wait > 0:
                    if run.main_finished and wait > SEARCH_PATIENCE_SECONDS:
                        break
                    await asyncio.sleep(min(wait, 1.0))
                    continue
                company, _ = run.for_search.popleft()
                result = await process(company)
                if result.url_read.search_busy and result.needs_source:
                    run.for_search.append((company, result))
                    await asyncio.sleep(1.0)
                else:
                    await finished(result)
            # Out of free searches for now: "needs source", can be looked up
            # again on another day with one button.
            while run.for_search and not run.stop:
                await finished(run.for_search.popleft()[1])

        async def watch_control(tasks: list[asyncio.Task]) -> None:
            """Stop/Pause take effect within a second: companies being
            processed right now are dropped and stay "pending"."""
            while True:
                try:
                    control = await get_control(self.redis, job_id)
                except Exception:  # noqa: BLE001 - Redis hiccup: ask again in a second
                    control = None
                if control in ("cancel", "pause"):
                    run.stop = control
                    for t in tasks:
                        t.cancel()
                    return
                await asyncio.sleep(1)

        async def report_waiting() -> None:
            """Tells the user WHY nothing moves, while nothing moves."""
            shown = None
            known_refused: set[str] = set()
            while True:
                try:
                    await connection.check()
                    capacity = getattr(router, "capacity", None)
                    note = "No internet connection. Processing continues by itself when it is back."
                    if connection.is_up:
                        note = capacity.note() if capacity else None
                    if note:
                        await self.redis.set(job_note_key(job_id), note, ex=60)
                    elif shown:
                        await self.redis.delete(job_note_key(job_id))
                    if note != shown:
                        shown = note
                        await self._publish(job_id, SSEEventType.STATUS_CHANGE, {"status": "RUNNING", "note": note})
                    if capacity and (new := capacity.refused.keys() - known_refused):
                        await self._store_refused_keys({ref: capacity.refused[ref] for ref in new})
                        known_refused |= new
                except Exception:  # noqa: BLE001 - display only
                    logger.warning("Could not update the waiting note", exc_info=True)
                await asyncio.sleep(10)

        saver = asyncio.create_task(saver_loop())
        reporter = asyncio.create_task(report_waiting())
        main = [asyncio.create_task(worker()) for _ in range(min(concurrency, len(companies)))]
        searchers = [asyncio.create_task(search_worker()) for _ in range(min(4, len(companies)) if search_pool else 0)]
        watcher = asyncio.create_task(watch_control([*main, *searchers]))

        async def all_work() -> None:
            await self._join(main, saver)
            search_pool.on_hold = False
            run.main_finished = True
            await self._join(searchers, saver)

        try:
            await all_work()
        finally:
            for task in (*main, *searchers, watcher, reporter):
                task.cancel()
            await asyncio.gather(*main, *searchers, watcher, reporter, return_exceptions=True)
            # A save that is under way finishes first. Cancelling it would
            # not stop its write to disk, and the last save() below would
            # write the same file at the same time.
            async with save_lock:
                saver.cancel()
            await asyncio.gather(saver, return_exceptions=True)
            close_router(router)
            # Also on a crash: whatever is finished gets saved.
            await save()

        async with self.session_factory() as session:
            job = await session.get(Job, job_id)
            job.status = {"cancel": "CANCELLED", "pause": "PAUSED"}.get(run.stop, "COMPLETED")
            job.finished_at = datetime.now(timezone.utc)
            await session.commit()
            final = {
                "status": job.status, "done": job.done, "failed": job.failed,
                "needs_source": job.needs_source, "total": job.total,
            }
        await self._publish(
            job_id,
            SSEEventType.COMPLETE if final["status"] == "COMPLETED" else SSEEventType.STATUS_CHANGE,
            final,
        )

    async def _store_refused_keys(self, refused: dict[str, str]) -> None:
        async with self.session_factory() as session:
            for key_ref, problem in refused.items():
                await session.execute(
                    update(UserApiKey).where(UserApiKey.id == key_ref.removeprefix("user-")).values(
                        problem=problem, checked_at=datetime.now(timezone.utc)
                    )
                )
            await session.commit()

    @staticmethod
    async def _join(tasks: list[asyncio.Task], saver: asyncio.Task) -> None:
        """Waits for the workers. Any unexpected error - in a worker or in the
        saver - ends the job at once instead of running on unsaved."""
        waiting = set(tasks)
        while waiting:
            done, waiting = await asyncio.wait({*waiting, saver}, return_when=asyncio.FIRST_COMPLETED)
            waiting.discard(saver)
            for task in done:
                if not task.cancelled() and (error := task.exception()):
                    raise error
            if saver in done:
                raise RuntimeError("Saving results stopped unexpectedly")

    async def _save_batch(self, run: _Run, writer: ParquetBatchWriter, batch: list[CompanyResult]) -> None:
        """Disk first, then the database, in that order."""
        await asyncio.to_thread(writer.write, batch)
        async with self.session_factory() as session:
            await session.execute(
                update(CompanyInput.__table__).where(CompanyInput.__table__.c.id == bindparam("company_id")),
                [_company_update(run.job_id, r) for r in batch],
            )
            counts = await status_counts(session, run.project_id)
            await session.execute(
                update(Job).where(Job.id == run.job_id).values(
                    total=sum(counts.values()), done=counts.get("done", 0),
                    failed=counts.get("failed", 0), needs_source=counts.get("needs_source", 0),
                )
            )
            await session.commit()

    async def _publish_result(self, run: _Run, result: CompanyResult) -> None:
        await self._publish(
            run.job_id,
            SSEEventType.COMPANY_DONE if result.success else SSEEventType.COMPANY_FAILED,
            {
                "company_id": result.company_id,
                "company_name": result.company_name,
                "needs_source": result.needs_source,
                "products_count": len(result.profile.products) if result.profile else 0,
                "error": result.error,
            },
        )
        processed = run.done + run.failed + run.needs_source
        await self._publish(
            run.job_id,
            SSEEventType.PROGRESS,
            {
                "done": run.done, "failed": run.failed, "needs_source": run.needs_source, "total": run.total,
                "percent": round(100 * processed / run.total, 2) if run.total else 0.0,
            },
        )


def _company_update(job_id: str, result: CompanyResult) -> dict:
    """Every column is always present: one statement updates the whole batch."""
    profile, read = result.profile, result.url_read
    products = len(profile.products) if profile else 0
    return {
        "company_id": result.company_id,
        "status": "failed" if not result.success else "needs_source" if result.needs_source else "done",
        "url_read_source": read.source.value,
        "url_read_success": read.success,
        "url_markdown_tokens": read.token_estimate,
        "url_error": (read.error or "")[:200] or None,
        "source_url": (read.url or "")[:500] or None,
        "processing_time_ms": result.processing_time_ms,
        "last_job_id": job_id,
        "description": profile.description if profile else result.description,
        "roles_json": json.dumps([r.model_dump() for r in profile.roles]) if profile else None,
        "has_new_roles": False,
        "display_label": (profile.summary_label() or None) if profile else None,
        "confidence_level": (profile.confidence or None) if profile else None,
        "classification_confidence": None,
        "products_count": products,
        "proven_count": products,
        "error_message": result.error,
        "updated_at": datetime.now(timezone.utc),
    }
