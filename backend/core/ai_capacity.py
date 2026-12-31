"""
What to do when the AI can't answer right now.

Free keys run out of quota every day. That is not the company's fault, so a
company is never marked "failed" for it: the call waits and tries again until
some key has quota. Only two things end the waiting:

  - every key was REFUSED (wrong key, no paid plan ...): `NoUsableKeys`. The
    job stops with that message and its companies stay "pending".
  - the AI answers for other companies but keeps breaking on this one: then
    it really is this company, and the error is passed on.
"""
from __future__ import annotations

import asyncio
import random
import re
import time

import litellm
from litellm import Router
from litellm.types.router import RouterRateLimitError, RouterRateLimitErrorBasic

# Retries for an error that other companies don't have.
_OWN_ERROR_TRIES = 4
_TOO_LONG_RE = re.compile(r"request too large|context[ _]length|maximum context|too many tokens|reduce (?:your|the) (?:message|prompt)", re.I)


class NoUsableKeys(RuntimeError):
    pass


class SourceTooLong(RuntimeError):
    """The text doesn't fit the model (or a free key's per-minute limit)."""


class Capacity:
    """One per job, at `router.capacity`. Filled by llm_router's error hook."""

    def __init__(self, deployments: dict[str, int | None]):
        """`deployments`: id -> tokens it accepts per minute (None = no limit)."""
        self.keys = {d.split("__", 1)[0] for d in deployments}
        self.tokens_per_minute = deployments
        self.refused: dict[str, str] = {}  # key_ref -> why
        self.resting: dict[str, float] = {}  # deployment id -> monotonic time it has quota again
        self.deployments = list(deployments)
        self.last_answer = time.monotonic()
        self.waiting = 0

    def all_refused(self) -> bool:
        return bool(self.keys) and self.keys <= self.refused.keys()

    def fits(self, messages: list[dict]) -> bool:
        """Can any usable key take this text at all? If not, the router would
        answer "busy" for ever."""
        limits = [t for d, t in self.tokens_per_minute.items() if d.split("__", 1)[0] not in self.refused]
        if not limits or None in limits:
            return True
        return litellm.token_counter(model="gpt-3.5-turbo", messages=messages) < max(limits)

    def note(self) -> str | None:
        """One sentence for the user while nothing moves, else None."""
        if not self.waiting or time.monotonic() - self.last_answer < 60:
            return None
        now = time.monotonic()
        usable = [d for d in self.deployments if d.split("__", 1)[0] not in self.refused]
        waits = [self.resting.get(d, 0) - now for d in usable]
        if waits and min(waits) > 0:
            minutes = max(1, round(min(waits) / 60))
            when = f"about {minutes} min" if minutes < 90 else f"about {round(minutes / 60)} hours"
            return f"The free AI quota is used up for now. Processing continues by itself in {when}."
        return "Waiting for the AI service to answer. Processing continues by itself."


def is_rate_limit(exc: Exception) -> bool:
    return isinstance(exc, (litellm.RateLimitError, RouterRateLimitError, RouterRateLimitErrorBasic))


def _temporary(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    try:
        status = int(status)
    except (TypeError, ValueError):
        status = None
    # 401/402/403/404: this key or model is refused, another may work.
    return isinstance(exc, (litellm.Timeout, litellm.APIConnectionError, asyncio.TimeoutError)) or (
        status is not None and (status in (401, 402, 403, 404, 408, 409, 425, 498, 499) or status >= 500)
    )


async def complete(router: Router, *, prefer: str | None = None, **kwargs):
    """router.acompletion(), but patient. See the module docstring.

    `prefer`: a model group asked first, once and without waiting. When it is
    busy, out of quota or fails, the `model` group answers straight away."""
    capacity: Capacity | None = getattr(router, "capacity", None)
    if prefer and prefer in (getattr(router, "model_names", None) or []):
        try:
            response = await router.acompletion(**{**kwargs, "model": prefer, "num_retries": 0})
            if capacity is not None:
                capacity.last_answer = time.monotonic()
            return response
        except Exception:  # noqa: BLE001 - the `model` group takes over
            pass
    if capacity is None:
        return await router.acompletion(**kwargs)
    own_errors, pause, waiting = 0, 2.0, False
    started = time.monotonic()
    try:
        while True:
            if capacity.all_refused():
                raise NoUsableKeys(" ".join(dict.fromkeys(capacity.refused.values())))
            if not capacity.fits(kwargs["messages"]):
                raise SourceTooLong("The text is longer than the available keys accept")
            try:
                response = await router.acompletion(**kwargs)
                capacity.last_answer = time.monotonic()
                return response
            except Exception as exc:
                if _TOO_LONG_RE.search(str(exc)):
                    raise SourceTooLong(str(exc)[:300]) from exc
                if not is_rate_limit(exc):
                    if not _temporary(exc):
                        raise
                    # Others get answers, this one doesn't.
                    own_errors += 1
                    if own_errors >= _OWN_ERROR_TRIES and capacity.last_answer > started:
                        raise
            if not waiting:
                waiting = True
                capacity.waiting += 1
            # Random, so waiting companies don't all come back at once.
            await asyncio.sleep(random.uniform(0.5, 1.0) * pause)
            pause = min(pause * 2, 30.0)
    finally:
        if waiting:
            capacity.waiting -= 1
