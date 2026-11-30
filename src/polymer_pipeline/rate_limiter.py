"""Rate limiter por API usando sliding window.

Cada API tiene su propia instancia de RateLimiter que controla
la velocidad de peticiones de forma independiente.
"""

from __future__ import annotations

import asyncio
import logging
import time
import weakref

logger = logging.getLogger(__name__)


class RateLimiter:
    """Rate limiter async con sliding window.

    Ejemplo::

        limiter = RateLimiter(max_requests=40, window_seconds=1.0)

        async with limiter:
            resp = await session.get(url)
    """

    def __init__(self, max_requests: int, window_seconds: float = 1.0, name: str = ""):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.name = name
        self._timestamps: list[float] = []
        # One lock per event loop: each Streamlit run calls asyncio.run with a
        # new loop, and an asyncio.Lock used under one loop cannot be awaited
        # under another.
        self._locks: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[loop] = lock
        return lock

    async def acquire(self) -> None:
        """Adquiere un permiso. Bloquea si se excede el rate limit.

        The slot is reserved while holding the lock and the wait happens after
        releasing it, so other callers are not blocked behind a sleeping one.
        """
        async with self._get_lock():
            now = time.monotonic()
            self._timestamps = [
                t for t in self._timestamps if now - t < self.window_seconds
            ]
            slot = now
            if len(self._timestamps) >= self.max_requests:
                # Earliest moment a slot frees up, counting reserved future slots.
                slot = max(now, self._timestamps[-self.max_requests] + self.window_seconds)
            self._timestamps.append(slot)
        wait_time = slot - now
        if wait_time > 0:
            logger.debug("[%s] Rate limit: esperando %.2fs", self.name, wait_time)
            await asyncio.sleep(wait_time)

    async def __aenter__(self) -> RateLimiter:
        await self.acquire()
        return self

    async def __aexit__(self, *args) -> None:
        pass


# ── Instancias por API ────────────────────────────────────────────────

RATE_LIMITERS: dict[str, RateLimiter] = {}

# OpenAlex y MDPI comparten la misma API
_openalex_limiter = RateLimiter(max_requests=9, window_seconds=1.0, name="OpenAlex")

RATE_LIMITERS = {
    "Crossref": RateLimiter(max_requests=40, window_seconds=1.0, name="Crossref"),
    "PubMed": RateLimiter(max_requests=9, window_seconds=1.0, name="PubMed"),
    "Springer": RateLimiter(max_requests=8, window_seconds=1.0, name="Springer"),
    "Elsevier": RateLimiter(max_requests=5, window_seconds=1.0, name="Elsevier"),
    "OpenAlex": _openalex_limiter,
    "MDPI": _openalex_limiter,  # Misma instancia que OpenAlex
    "SemanticScholar": RateLimiter(max_requests=8, window_seconds=1.0, name="SemanticScholar"),
    "Lens": RateLimiter(max_requests=8, window_seconds=1.0, name="Lens"),
}


def get_rate_limiter(source: str) -> RateLimiter:
    """Obtiene el rate limiter para una fuente dada."""
    return RATE_LIMITERS.get(source, RateLimiter(max_requests=10, window_seconds=1.0, name=source))
