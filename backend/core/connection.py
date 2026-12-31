"""
Is the internet up?

Without this question, one night without internet would mark thousands of
companies "no source found". When it was down while a company was being
looked up, the company is simply looked up again once it is back.
"""
from __future__ import annotations

import asyncio
import time

_HOSTS = (("api.groq.com", 443), ("1.1.1.1", 443), ("www.google.com", 443))
_FRESH_S = 5.0


async def _reachable(host: str, port: int) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=5)
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    return True


class Connection:
    def __init__(self) -> None:
        self._checked = float("-inf")
        self._up = True
        self._last_down = float("-inf")
        self._lock = asyncio.Lock()

    @property
    def is_up(self) -> bool:
        """The last known answer, without asking again."""
        return self._up

    async def check(self) -> bool:
        async with self._lock:
            if time.monotonic() - self._checked < _FRESH_S:
                return self._up
            self._up = False
            for host, port in _HOSTS:
                if await _reachable(host, port):
                    self._up = True
                    break
            self._checked = time.monotonic()
            if not self._up:
                self._last_down = self._checked
            return self._up

    async def was_up_since(self, moment: float) -> bool:
        return await self.check() and self._last_down < moment

    async def wait_until_up(self) -> None:
        while not await self.check():
            await asyncio.sleep(_FRESH_S)
