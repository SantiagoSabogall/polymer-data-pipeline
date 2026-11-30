"""Tests for cache keys and for caching only complete fetch results."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from polymer_pipeline.cache import make_cache_key
from polymer_pipeline.http import PageFetcher


class _FakeResp:
    def __init__(self, status: int, payload: dict | None = None) -> None:
        self.status = status
        self._payload = payload or {}
        self.headers: dict = {}

    async def json(self) -> dict:
        return self._payload

    async def text(self) -> str:
        return ""

    async def release(self) -> None:
        return None


def _crossref_page(n: int, total: int) -> dict:
    return {"message": {"total-results": total, "items": [
        {"title": [f"T{i}"], "DOI": f"10.1/{i}"} for i in range(n)
    ]}}


class TestMakeCacheKey(unittest.TestCase):
    def test_different_params_give_different_keys(self) -> None:
        base = make_cache_key("PubMed", "(a)", max_results=50, preserve_quotes=False)
        self.assertNotEqual(
            base, make_cache_key("PubMed", "(a)", max_results=1000, preserve_quotes=False),
        )
        self.assertNotEqual(
            base, make_cache_key("PubMed", "(a)", max_results=50, preserve_quotes=True),
        )
        self.assertNotEqual(
            make_cache_key("Crossref", "(a)", title_abs_only=False),
            make_cache_key("Crossref", "(a)", title_abs_only=True),
        )

    def test_same_params_any_order_give_same_key(self) -> None:
        self.assertEqual(
            make_cache_key("Lens", "(a)", max_results=5, preserve_quotes=True),
            make_cache_key("Lens", "(a)", preserve_quotes=True, max_results=5),
        )

    def test_source_and_query_are_part_of_key(self) -> None:
        self.assertNotEqual(make_cache_key("Lens", "(a)"), make_cache_key("Lens", "(b)"))
        self.assertNotEqual(make_cache_key("Lens", "(a)"), make_cache_key("MDPI", "(a)"))


class TestPageFetcherComplete(unittest.TestCase):
    def _fetcher(self) -> PageFetcher:
        return PageFetcher(
            url="https://example.org",
            batch_size=2,
            sleep_between=0,
            total_limit=6,
            build_params=lambda start: {"offset": start},
            extract_items=lambda d: d["message"]["items"],
            extract_total=lambda d: d["message"]["total-results"],
        )

    def test_failed_batch_marks_incomplete(self) -> None:
        responses = [
            _FakeResp(200, _crossref_page(2, 6)),
            _FakeResp(500),
            _FakeResp(200, _crossref_page(2, 6)),
        ]
        fetcher = self._fetcher()
        with patch("polymer_pipeline.http.request_with_retry",
                   AsyncMock(side_effect=responses)):
            items = asyncio.run(fetcher.run(MagicMock()))
        self.assertEqual(len(items), 4)
        self.assertFalse(fetcher.complete)

    def test_all_batches_ok_is_complete(self) -> None:
        responses = [_FakeResp(200, _crossref_page(2, 4)), _FakeResp(200, _crossref_page(2, 4))]
        fetcher = self._fetcher()
        with patch("polymer_pipeline.http.request_with_retry",
                   AsyncMock(side_effect=responses)):
            items = asyncio.run(fetcher.run(MagicMock()))
        self.assertEqual(len(items), 4)
        self.assertTrue(fetcher.complete)


class TestPageFetcherLimit(unittest.TestCase):
    def _fetcher(self, total_limit: int, initial_start: int = 0) -> PageFetcher:
        return PageFetcher(
            url="https://example.org",
            batch_size=100,
            sleep_between=0,
            total_limit=total_limit,
            build_params=lambda start: {"offset": start},
            extract_items=lambda d: d["message"]["items"],
            extract_total=lambda d: d["message"]["total-results"],
            initial_start=initial_start,
        )

    def test_results_are_trimmed_to_total_limit(self) -> None:
        responses = [_FakeResp(200, _crossref_page(100, 1000)) for _ in range(3)]
        mock_req = AsyncMock(side_effect=responses)
        fetcher = self._fetcher(250)
        with patch("polymer_pipeline.http.request_with_retry", mock_req):
            items = asyncio.run(fetcher.run(MagicMock()))
        self.assertEqual(len(items), 250)
        self.assertEqual(mock_req.await_count, 3)
        self.assertTrue(fetcher.complete)

    def test_one_based_start_requests_same_number_of_batches(self) -> None:
        responses = [_FakeResp(200, _crossref_page(100, 1000)) for _ in range(3)]
        mock_req = AsyncMock(side_effect=responses)
        fetcher = self._fetcher(250, initial_start=1)
        with patch("polymer_pipeline.http.request_with_retry", mock_req):
            items = asyncio.run(fetcher.run(MagicMock()))
        self.assertEqual(len(items), 250)
        self.assertEqual(mock_req.await_count, 3)

    def test_under_limit_stops_at_total(self) -> None:
        responses = [_FakeResp(200, _crossref_page(100, 150)), _FakeResp(200, _crossref_page(50, 150))]
        fetcher = self._fetcher(250)
        with patch("polymer_pipeline.http.request_with_retry",
                   AsyncMock(side_effect=responses)):
            items = asyncio.run(fetcher.run(MagicMock()))
        self.assertEqual(len(items), 150)


class TestFetchersCacheOnlyComplete(unittest.TestCase):
    """Crossref/Springer/Elsevier must not cache results with a failed batch."""

    def _run_page_fetcher(self, module_name: str, fn_name: str, responses, **env):
        import importlib

        module = importlib.import_module(f"polymer_pipeline.fetchers.{module_name}")
        set_cache = MagicMock()
        patches = [
            patch.object(module, "get_cached", return_value=None),
            patch.object(module, "set_cache", set_cache),
            patch("polymer_pipeline.http.request_with_retry", AsyncMock(side_effect=responses)),
        ]
        for name, value in env.items():
            patches.append(patch.object(module, name, return_value=value))
        for p in patches:
            p.start()
        try:
            result = asyncio.run(getattr(module, fn_name)("(polyester)"))
        finally:
            for p in reversed(patches):
                p.stop()
        return result, set_cache

    def test_crossref_partial_is_not_cached(self) -> None:
        responses = [_FakeResp(200, _crossref_page(100, 250)), _FakeResp(503),
                     _FakeResp(200, _crossref_page(50, 250))]
        result, set_cache = self._run_page_fetcher("crossref", "fetch_crossref", responses)
        self.assertEqual(len(result), 150)
        set_cache.assert_not_called()

    def test_crossref_complete_is_cached_with_param_key(self) -> None:
        responses = [_FakeResp(200, _crossref_page(3, 3))]
        result, set_cache = self._run_page_fetcher("crossref", "fetch_crossref", responses)
        self.assertEqual(len(result), 3)
        set_cache.assert_called_once()
        key = set_cache.call_args.args[0]
        self.assertEqual(
            key,
            make_cache_key(
                "Crossref", "(polyester)", title_abs_only=False, preserve_quotes=False,
                max_results=250,
            ),
        )

    def test_springer_partial_is_not_cached(self) -> None:
        page = {"records": [{"title": "A", "doi": "10.1/a"}] * 25, "result": [{"total": "75"}]}
        responses = [_FakeResp(200, page), _FakeResp(500), _FakeResp(200, page)]
        _, set_cache = self._run_page_fetcher(
            "springer", "fetch_springer", responses, get_springer_api_key="k",
        )
        set_cache.assert_not_called()

    def test_elsevier_partial_is_not_cached(self) -> None:
        page = {"search-results": {"opensearch:totalResults": "75",
                                   "entry": [{"dc:title": "A"}] * 25}}
        responses = [_FakeResp(200, page), _FakeResp(500), _FakeResp(200, page)]
        _, set_cache = self._run_page_fetcher(
            "elsevier", "fetch_elsevier", responses, get_elsevier_api_key="k",
        )
        set_cache.assert_not_called()


class TestLensAndS2CacheOnlyComplete(unittest.TestCase):
    def _run(self, module_name: str, fn_name: str, responses, **env):
        import importlib

        module = importlib.import_module(f"polymer_pipeline.fetchers.{module_name}")
        set_cache = MagicMock()
        patches = [
            patch.object(module, "get_cached", return_value=None),
            patch.object(module, "set_cache", set_cache),
            patch.object(module, "request_with_retry", AsyncMock(side_effect=responses)),
        ] + [patch.object(module, k, return_value=v) for k, v in env.items()]
        for p in patches:
            p.start()
        try:
            result = asyncio.run(getattr(module, fn_name)("(polyester)", max_results=4))
        finally:
            for p in reversed(patches):
                p.stop()
        return result, set_cache

    def test_lens_error_after_first_page_is_not_cached(self) -> None:
        page = {"data": [{"title": "A"}, {"title": "B"}]}
        with patch("polymer_pipeline.fetchers.lens.LENS_MAX_SIZE", 2):
            result, set_cache = self._run(
                "lens", "fetch_lens", [_FakeResp(200, page), _FakeResp(500)],
                get_lens_api_key="k",
            )
        self.assertEqual(len(result), 2)
        set_cache.assert_not_called()

    def test_s2_error_after_first_page_is_not_cached(self) -> None:
        page = {"data": [{"title": "A"}, {"title": "B"}], "token": "next"}
        with patch("polymer_pipeline.fetchers.semantic_scholar._throttle", AsyncMock()):
            result, set_cache = self._run(
                "semantic_scholar", "fetch_semantic_scholar",
                [_FakeResp(200, page), _FakeResp(500)],
            )
        self.assertEqual(len(result), 2)
        set_cache.assert_not_called()


class TestFetcherCacheKeys(unittest.TestCase):
    """Every fetcher builds its cache key from all parameters that change results."""

    def _key_for(self, module_name: str, fn_name: str, **kwargs) -> str:
        import importlib

        module = importlib.import_module(f"polymer_pipeline.fetchers.{module_name}")
        get_cached = MagicMock(return_value=["cached"])
        with patch.object(module, "get_cached", get_cached):
            result = asyncio.run(getattr(module, fn_name)("(polyester)", **kwargs))
        self.assertEqual(result, ["cached"])
        return get_cached.call_args.args[0]

    def test_max_results_changes_key(self) -> None:
        for module_name, fn_name in [
            ("crossref", "fetch_crossref"),
            ("springer", "fetch_springer"),
            ("elsevier", "fetch_elsevier"),
            ("pubmed", "fetch_pubmed"),
            ("openalex", "fetch_openalex"),
            ("mdpi", "fetch_mdpi"),
            ("lens", "fetch_lens"),
            ("semantic_scholar", "fetch_semantic_scholar"),
        ]:
            with self.subTest(fetcher=fn_name):
                self.assertNotEqual(
                    self._key_for(module_name, fn_name, max_results=50),
                    self._key_for(module_name, fn_name, max_results=1000),
                )

    def test_preserve_quotes_changes_key(self) -> None:
        for module_name, fn_name in [
            ("crossref", "fetch_crossref"),
            ("springer", "fetch_springer"),
            ("elsevier", "fetch_elsevier"),
            ("pubmed", "fetch_pubmed"),
            ("openalex", "fetch_openalex"),
            ("mdpi", "fetch_mdpi"),
            ("lens", "fetch_lens"),
            ("semantic_scholar", "fetch_semantic_scholar"),
        ]:
            with self.subTest(fetcher=fn_name):
                self.assertNotEqual(
                    self._key_for(module_name, fn_name, preserve_quotes=False),
                    self._key_for(module_name, fn_name, preserve_quotes=True),
                )

    def test_title_abs_only_changes_key(self) -> None:
        for module_name, fn_name in [
            ("crossref", "fetch_crossref"),
            ("openalex", "fetch_openalex"),
            ("mdpi", "fetch_mdpi"),
        ]:
            with self.subTest(fetcher=fn_name):
                self.assertNotEqual(
                    self._key_for(module_name, fn_name, title_abs_only=False),
                    self._key_for(module_name, fn_name, title_abs_only=True),
                )


if __name__ == "__main__":
    unittest.main()
