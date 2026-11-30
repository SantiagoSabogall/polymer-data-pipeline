"""Tests for per-request rate limiting and event-loop-safe limiter locks."""

from __future__ import annotations

import asyncio
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from polymer_pipeline.http import PageFetcher, request_with_retry
from polymer_pipeline.rate_limiter import RateLimiter


class _CountingLimiter:
    def __init__(self) -> None:
        self.calls = 0

    async def acquire(self) -> None:
        self.calls += 1


class _Resp:
    def __init__(self, status: int, payload: dict | None = None) -> None:
        self.status = status
        self.headers: dict = {}
        self._payload = payload or {}

    async def json(self):
        return self._payload

    async def release(self) -> None:
        return None


class TestRateLimiterEventLoops(unittest.TestCase):
    def test_contended_limiter_works_in_two_event_loops(self) -> None:
        limiter = RateLimiter(max_requests=1, window_seconds=0.02, name="t")

        async def burst() -> None:
            await asyncio.gather(*(limiter.acquire() for _ in range(3)))

        asyncio.run(burst())
        # A second asyncio.run (a new Streamlit run) must not raise
        # "bound to a different event loop".
        asyncio.run(burst())

    def test_limit_is_enforced(self) -> None:
        limiter = RateLimiter(max_requests=2, window_seconds=0.1, name="t")

        async def burst() -> float:
            start = time.monotonic()
            await asyncio.gather(*(limiter.acquire() for _ in range(5)))
            return time.monotonic() - start

        # 5 permits at 2 per 0.1 s need at least two full windows.
        self.assertGreaterEqual(asyncio.run(burst()), 0.19)

    def test_lock_is_not_held_while_waiting(self) -> None:
        limiter = RateLimiter(max_requests=1, window_seconds=0.2, name="t")

        async def scenario() -> bool:
            await limiter.acquire()
            waiter = asyncio.create_task(limiter.acquire())
            await asyncio.sleep(0.02)
            # While the waiter sleeps for its slot, the lock must be free.
            locked = limiter._get_lock().locked()
            await waiter
            return locked

        self.assertFalse(asyncio.run(scenario()))


class TestPerRequestLimiting(unittest.TestCase):
    def test_request_with_retry_acquires_per_attempt(self) -> None:
        session = MagicMock()
        session.request = AsyncMock(side_effect=[_Resp(500), _Resp(200)])
        limiter = _CountingLimiter()
        with patch("polymer_pipeline.http.asyncio.sleep", AsyncMock()):
            resp = asyncio.run(request_with_retry(
                session, "GET", "https://example.org", limiter=limiter,
            ))
        self.assertEqual(resp.status, 200)
        self.assertEqual(limiter.calls, 2)

    def test_request_without_limiter_unchanged(self) -> None:
        session = MagicMock()
        session.request = AsyncMock(return_value=_Resp(200))
        resp = asyncio.run(request_with_retry(session, "GET", "https://example.org"))
        self.assertEqual(resp.status, 200)
        self.assertEqual(session.request.await_count, 1)

    def test_page_fetcher_acquires_per_page(self) -> None:
        page = {"message": {"total-results": 6, "items": [{"i": 1}, {"i": 2}]}}
        session = MagicMock()
        session.request = AsyncMock(side_effect=[_Resp(200, page) for _ in range(3)])
        limiter = _CountingLimiter()
        fetcher = PageFetcher(
            url="https://example.org", batch_size=2, sleep_between=0, total_limit=6,
            build_params=lambda s: {"offset": s},
            extract_items=lambda d: d["message"]["items"],
            extract_total=lambda d: d["message"]["total-results"],
            limiter=limiter,
        )
        items = asyncio.run(fetcher.run(session))
        self.assertEqual(len(items), 6)
        self.assertEqual(limiter.calls, 3)


if __name__ == "__main__":
    unittest.main()
