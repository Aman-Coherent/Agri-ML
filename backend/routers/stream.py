from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from backend.auth.jwt_verify import AuthenticatedUser, get_current_user
from backend.auth.tickets import create_ticket, read_ticket
from backend.db.database import get_session
from backend.db.models import Job
from backend.dependencies import redis_dependency
from backend.workers.sse_publisher import channel_name, get_events_since

router = APIRouter(prefix="/api/stream", tags=["stream"])

_TICKET_SECONDS = 12 * 3600


@router.post("/{job_id}/ticket")
async def stream_ticket(
    job_id: str,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(redis_dependency),
):
    """The browser's EventSource can't send a login header: it gets a ticket
    that only opens this one job's progress."""
    job = await session.get(Job, job_id)
    if job is None or job.user_id != user.id:
        raise HTTPException(404, "Job not found")
    return {"ticket": await create_ticket(redis, "stream", job_id, _TICKET_SECONDS)}


@router.get("/{job_id}")
async def stream_job(
    job_id: str,
    request: Request,
    ticket: str,
    last_event_id_header: str | None = Header(default=None, alias="Last-Event-ID"),
    last_event_id: str | None = None,  # query param fallback — native EventSource can't set custom headers
    redis: Redis = Depends(redis_dependency),
):
    if await read_ticket(redis, "stream", ticket) != job_id:
        raise HTTPException(401, "This progress link has expired")

    async def event_generator():
        effective_last_id = last_event_id_header or last_event_id
        last_seq = int(effective_last_id) if effective_last_id and effective_last_id.isdigit() else None

        # Listen first, then replay: nothing published in between is lost.
        pubsub = redis.pubsub()
        await pubsub.subscribe(channel_name(job_id))
        try:
            # Only a reconnecting tab needs what it missed; a fresh page gets
            # its numbers from the job itself.
            if last_seq is not None:
                for event in await get_events_since(redis, job_id, last_seq):
                    last_seq = event.seq
                    yield {"id": str(event.seq), "event": event.event.value, "data": event.model_dump_json()}
            while True:
                if await request.is_disconnected():
                    break
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=15.0)
                if message is None:
                    yield {"event": "heartbeat", "data": "{}"}
                    continue
                raw = message["data"]
                raw_str = raw.decode() if isinstance(raw, bytes) else raw
                parsed = json.loads(raw_str)
                if last_seq is not None and parsed.get("seq", 0) <= last_seq:
                    continue  # already sent by the replay
                yield {"id": str(parsed.get("seq", 0)), "event": parsed.get("event", "message"), "data": raw_str}
        finally:
            await pubsub.unsubscribe(channel_name(job_id))
            await pubsub.aclose()

    return EventSourceResponse(event_generator())
