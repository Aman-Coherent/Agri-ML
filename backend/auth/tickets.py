"""
Links the browser opens by itself (a file download, the live progress stream)
can't carry the login header. They get a random ticket instead of the login
token: it only opens that one thing and expires by itself, so a copied link
or a server log never gives access to the account.
"""
from __future__ import annotations

import secrets

from redis.asyncio import Redis


def _key(purpose: str, ticket: str) -> str:
    return f"ticket:{purpose}:{ticket}"


async def create_ticket(redis: Redis, purpose: str, value: str, seconds: int) -> str:
    ticket = secrets.token_urlsafe(32)
    await redis.set(_key(purpose, ticket), value, ex=seconds)
    return ticket


async def read_ticket(redis: Redis, purpose: str, ticket: str) -> str | None:
    value = await redis.get(_key(purpose, ticket))
    return value.decode() if isinstance(value, bytes) else value
