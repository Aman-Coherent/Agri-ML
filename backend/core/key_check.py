"""
Does an API key really work? Asked when a key is added and before every run,
so a job doesn't send thousands of companies to keys that refuse every call.

The reason is stored on the key (user_api_keys.problem) and shown in
Settings. "Out of quota for now" is not a problem: that passes by itself.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import UserApiKey

logger = logging.getLogger("key_check")

CHECKED_PROVIDERS = ("groq", "mistral")
_NAMES = {"groq": "Groq", "mistral": "Mistral"}


def refusal_text(provider: str | None, status: int) -> str:
    """Plain-English reason for a refused key."""
    name = _NAMES.get(provider or "", "The AI provider")
    if status == 402:
        if provider == "mistral":
            return "Mistral refuses this key: its account has no paid plan, and Mistral's free plan no longer includes API use."
        return f"{name} refuses this key: its account has no credit."
    if status == 401:
        return f"{name} does not accept this key: it is wrong or was deleted."
    return f"{name} refuses this key (error {status})."


async def key_problem(client: httpx.AsyncClient, provider: str, api_key: str) -> str | None:
    """None = works (or can't be told right now)."""
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        if provider == "groq":
            resp = await client.get("https://api.groq.com/openai/v1/models", headers=headers)
        else:  # the only way to see Mistral's "no plan" is to ask for something: 1 token
            resp = await client.post(
                "https://api.mistral.ai/v1/chat/completions", headers=headers,
                json={"model": "ministral-8b-latest", "max_tokens": 1, "messages": [{"role": "user", "content": "Hi"}]},
            )
    except httpx.HTTPError:
        return None
    if resp.status_code in (401, 402, 403):
        return refusal_text(provider, resp.status_code)
    if resp.status_code == 400 and "organization_restricted" in resp.text:
        return f"{_NAMES[provider]} has restricted the account of this key."
    return None


async def check_keys(session: AsyncSession, user_id: str, only: list[str] | None = None) -> None:
    """Checks the user's active Groq and Mistral keys and stores the answer."""
    query = select(UserApiKey).where(
        UserApiKey.user_id == user_id, UserApiKey.is_active.is_(True), UserApiKey.provider.in_(CHECKED_PROVIDERS)
    )
    if only is not None:
        query = query.where(UserApiKey.id.in_(only))
    keys = (await session.execute(query)).scalars().all()
    gate = asyncio.Semaphore(5)
    async with httpx.AsyncClient(timeout=15.0) as client:

        async def check(key: UserApiKey) -> str | None:
            async with gate:
                return await key_problem(client, key.provider, key.api_key)

        problems = await asyncio.gather(*(check(k) for k in keys))
    now = datetime.now(timezone.utc)
    for key, problem in zip(keys, problems):
        key.problem, key.checked_at = problem, now
    await session.commit()
    if bad := sum(p is not None for p in problems):
        logger.warning("%d of %d AI keys are refused by their provider", bad, len(keys))
