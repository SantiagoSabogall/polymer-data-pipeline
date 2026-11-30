"""Tests for the Lens fetcher rate-limit handling."""

from __future__ import annotations

import asyncio
import os
import unittest
from unittest import mock

from polymer_pipeline.fetchers import lens
from polymer_pipeline.http import MAX_RETRY_AFTER


class _Resp:
    def __init__(self, retry_after: str) -> None:
        self.status = 429
        self.headers = {"x-rate-limit-retry-after-seconds": retry_after}
        self.released = False

    async def release(self) -> None:
        self.released = True


class _Sess:
    def __init__(self, retry_after: str) -> None:
        self.retry_after = retry_after
        self.calls = 0
        self.responses: list[_Resp] = []

    async def request(self, *args, **kwargs) -> _Resp:
        self.calls += 1
        resp = _Resp(self.retry_after)
        self.responses.append(resp)
        return resp

    async def __aenter__(self) -> "_Sess":
        return self

    async def __aexit__(self, *args) -> None:
        return None


class LensRetryCapTest(unittest.TestCase):
    def _run(self, retry_after: str) -> tuple[list[float], mock.MagicMock, _Sess, list]:
        sleeps: list[float] = []
        session = _Sess(retry_after)

        async def fake_sleep(t, *args, **kwargs):
            sleeps.append(t)

        async def fake_make_session(*args, **kwargs):
            return session

        with mock.patch.dict(os.environ, {"LENS_API_KEY": "k"}), \
             mock.patch.object(lens, "get_cached", return_value=None), \
             mock.patch.object(lens, "set_cache") as set_cache, \
             mock.patch.object(lens, "make_session", fake_make_session), \
             mock.patch("asyncio.sleep", fake_sleep):
            result = asyncio.run(lens.fetch_lens("a", max_results=5))
        return sleeps, set_cache, session, result

    def test_long_lens_retry_header_aborts_without_sleeping_it(self) -> None:
        sleeps, set_cache, _, result = self._run("3600")
        self.assertTrue(all(t <= MAX_RETRY_AFTER for t in sleeps), sleeps)
        self.assertNotIn(3600, sleeps)
        self.assertEqual(result, [])
        set_cache.assert_not_called()

    def test_short_lens_retry_header_is_honoured_then_gives_up(self) -> None:
        sleeps, set_cache, _, result = self._run("5")
        self.assertIn(5, sleeps)
        self.assertTrue(all(t <= MAX_RETRY_AFTER for t in sleeps), sleeps)
        self.assertEqual(result, [])
        set_cache.assert_not_called()

    def test_429_responses_are_released(self) -> None:
        _, _, session, _ = self._run("3600")
        self.assertTrue(session.responses)
        self.assertTrue(all(r.released for r in session.responses))


if __name__ == "__main__":
    unittest.main()
