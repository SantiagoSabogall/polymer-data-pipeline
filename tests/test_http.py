"""Tests for polymer_pipeline.http.request_with_retry (429 / Retry-After)."""

from __future__ import annotations

import asyncio
import unittest
from email.utils import format_datetime
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from polymer_pipeline.http import MAX_RETRY_AFTER, PageFetcher, request_with_retry


class _Resp:
    def __init__(self, status: int, headers: dict | None = None) -> None:
        self.status = status
        self.headers = headers or {}
        self.release = AsyncMock()


def _session(*responses: _Resp) -> MagicMock:
    session = MagicMock()
    session.request = AsyncMock(side_effect=list(responses))
    return session


class TestRetryAfter(unittest.TestCase):
    def _call(self, session, **kwargs):
        sleep = AsyncMock()
        with patch("polymer_pipeline.http.asyncio.sleep", sleep):
            resp = asyncio.run(request_with_retry(session, "GET", "https://x.org", **kwargs))
        return resp, [c.args[0] for c in sleep.call_args_list]

    def test_long_retry_after_returns_429_without_sleeping(self) -> None:
        r429 = _Resp(429, {"Retry-After": "86400"})
        session = _session(r429)
        resp, sleeps = self._call(session)
        self.assertIs(resp, r429)
        self.assertEqual(resp.status, 429)
        self.assertEqual(sleeps, [])
        self.assertEqual(session.request.await_count, 1)

    def test_short_retry_after_is_waited_then_retried(self) -> None:
        ok = _Resp(200)
        resp, sleeps = self._call(_session(_Resp(429, {"Retry-After": "2"}), ok))
        self.assertIs(resp, ok)
        self.assertEqual(sleeps, [2.0])

    def test_http_date_retry_after_beyond_cap_returns_429(self) -> None:
        when = datetime.now(timezone.utc) + timedelta(hours=3)
        r429 = _Resp(429, {"Retry-After": format_datetime(when, usegmt=True)})
        resp, sleeps = self._call(_session(r429))
        self.assertIs(resp, r429)
        self.assertEqual(sleeps, [])

    def test_last_429_is_returned_after_retries(self) -> None:
        last = _Resp(429)
        resp, sleeps = self._call(_session(_Resp(429), _Resp(429), last), max_retries=3)
        self.assertIs(resp, last)
        self.assertEqual(len(sleeps), 2)
        self.assertTrue(all(s <= MAX_RETRY_AFTER for s in sleeps))

    def test_5xx_exhaustion_still_returns_none(self) -> None:
        resp, sleeps = self._call(_session(_Resp(500), _Resp(502)), max_retries=2)
        self.assertIsNone(resp)
        self.assertEqual(len(sleeps), 2)


class TestPageFetcherStopsOn429(unittest.TestCase):
    def test_429_stops_paging_and_marks_incomplete(self) -> None:
        fetcher = PageFetcher(
            url="https://x.org", batch_size=1, sleep_between=0, total_limit=5,
            build_params=lambda s: {}, extract_items=lambda d: [1],
            extract_total=lambda d: 99,
        )
        rrw = AsyncMock(return_value=_Resp(429))
        with patch("polymer_pipeline.http.request_with_retry", rrw):
            items = asyncio.run(fetcher.run(MagicMock()))
        self.assertEqual(items, [])
        self.assertFalse(fetcher.complete)
        self.assertEqual(rrw.await_count, 1)


class TestOpenAlexQuotaAbort(unittest.TestCase):
    def test_daily_quota_429_aborts_without_hanging(self) -> None:
        import aiohttp

        from polymer_pipeline.fetchers.openalex_base import paginated_fetch

        r429 = _Resp(429, {"Retry-After": "86400"})
        sleep = AsyncMock()
        with patch.object(aiohttp.ClientSession, "request", AsyncMock(return_value=r429)), \
             patch("polymer_pipeline.http.asyncio.sleep", sleep), \
             patch("polymer_pipeline.fetchers.openalex_base.asyncio.sleep", sleep):
            items, complete = asyncio.run(paginated_fetch(
                query="(a)", max_results=10, sleep=0, mailto=None, api_key=None,
                source_label="OpenAlex",
            ))
        self.assertEqual(items, [])
        self.assertFalse(complete)
        sleep.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
