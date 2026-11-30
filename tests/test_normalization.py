"""Tests for Crossref year and OpenAlex email normalization."""

from __future__ import annotations

import asyncio
import os
import unittest
from unittest.mock import AsyncMock, patch


class _Resp:
    def __init__(self, status: int, payload: dict | None = None) -> None:
        self.status = status
        self.headers: dict = {}
        self._payload = payload or {}

    async def json(self):
        return self._payload

    async def release(self) -> None:
        return None


class TestNormalizationFixes(unittest.TestCase):
    def test_crossref_null_date_parts_give_empty_year(self) -> None:
        from polymer_pipeline.fetchers import crossref

        page = {"message": {"total-results": 2, "items": [
            {"title": ["A"], "DOI": "10.1/a", "published-print": {"date-parts": [[None]]}},
            {"title": ["B"], "DOI": "10.1/b", "published-online": {"date-parts": [[2021, 3]]}},
        ]}}
        with patch.object(crossref, "get_cached", return_value=None), \
             patch.object(crossref, "set_cache"), \
             patch("polymer_pipeline.http.request_with_retry",
                   AsyncMock(return_value=_Resp(200, page))):
            items = asyncio.run(crossref.fetch_crossref("(a)", max_results=2))
        self.assertEqual([i["year"] for i in items], ["", "2021"])

    def test_openalex_email_has_no_placeholder_default(self) -> None:
        from polymer_pipeline.settings import get_openalex_email

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OPENALEX_EMAIL", None)
            self.assertIsNone(get_openalex_email())
        with patch.dict(os.environ, {"OPENALEX_EMAIL": "me@uni.edu"}):
            self.assertEqual(get_openalex_email(), "me@uni.edu")


if __name__ == "__main__":
    unittest.main()
