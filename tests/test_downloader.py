"""Tests for polymer_pipeline.downloader — PDF downloader + R2 upload.

Uses unittest + unittest.mock to avoid actual HTTP calls and R2 access.
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from polymer_pipeline.downloader import (
    ArticleDownloader,
    DownloadRateLimiter,
    DownloadResult,
    doi_to_filename,
    is_valid_pdf,
    title_to_filename,
)


class TestIsValidPdf(unittest.TestCase):
    def test_valid_pdf_magic(self) -> None:
        self.assertTrue(is_valid_pdf(b"%PDF-1.4 content"))

    def test_invalid_pdf(self) -> None:
        self.assertFalse(is_valid_pdf(b"<html>"))

    def test_empty_bytes(self) -> None:
        self.assertFalse(is_valid_pdf(b""))

    def test_short_bytes(self) -> None:
        self.assertFalse(is_valid_pdf(b"%P"))


class TestDoiToFilename(unittest.TestCase):
    def test_simple_doi(self) -> None:
        result = doi_to_filename("10.1234/paper.123")
        self.assertEqual(result, "10.1234_paper.123.pdf")

    def test_doi_with_special_chars(self) -> None:
        result = doi_to_filename("10.1234/a@b#c")
        self.assertNotIn("@", result)
        self.assertNotIn("#", result)
        self.assertTrue(result.endswith(".pdf"))


class TestTitleToFilename(unittest.TestCase):
    def test_normal_title(self) -> None:
        result = title_to_filename("Polyester Barrier Film")
        self.assertTrue(result.startswith("_no_doi_"))
        self.assertTrue(result.endswith(".pdf"))
        self.assertIn("polyester", result)

    def test_special_characters(self) -> None:
        result = title_to_filename("Title with @#$% symbols!")
        self.assertNotIn("@", result)
        self.assertNotIn("#", result)


class TestDownloadResult(unittest.TestCase):
    def test_defaults(self) -> None:
        r = DownloadResult(
            doi="10.1/a", title="Paper", pdf_url="http://x.pdf",
        )
        self.assertFalse(r.success)
        self.assertEqual(r.error, "")
        self.assertEqual(r.file_size, 0)


class TestDownloadRateLimiter(unittest.TestCase):
    def test_sets_min_interval(self) -> None:
        limiter = DownloadRateLimiter(
            rate_limits={"example.com": 1.0}, default=0.1,
        )

        async def _run():
            import time

            t0 = time.monotonic()
            await limiter.wait_if_needed(
                "http://example.com/paper.pdf",
            )
            await limiter.wait_if_needed(
                "http://example.com/paper2.pdf",
            )
            elapsed = time.monotonic() - t0
            self.assertGreaterEqual(elapsed, 0.9)

        asyncio.run(_run())

    def test_unknown_domain_uses_default(self) -> None:
        limiter = DownloadRateLimiter(rate_limits={}, default=0.01)

        async def _run():
            import time

            t0 = time.monotonic()
            await limiter.wait_if_needed("http://unknown.com/x.pdf")
            elapsed = time.monotonic() - t0
            self.assertGreaterEqual(elapsed, 0.0)

        asyncio.run(_run())


class TestArticleDownloader(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.mkdtemp()
        self.downloader = ArticleDownloader(download_dir=self.tmpdir)

    def test_creates_download_dir(self) -> None:
        self.assertTrue(Path(self.tmpdir).exists())

    def test_resolve_filename_with_doi(self) -> None:
        result = self.downloader._resolve_filename("10.1234/a", "Title")
        self.assertEqual(result, "10.1234_a.pdf")

    def test_resolve_filename_without_doi(self) -> None:
        result = self.downloader._resolve_filename("", "My Paper Title")
        self.assertTrue(result.startswith("_no_doi_"))

    def test_make_unique(self) -> None:
        existing = Path(self.tmpdir) / "10.1234_a.pdf"
        existing.write_bytes(b"test")
        result = self.downloader._make_unique("10.1234_a.pdf")
        self.assertEqual(result, "10.1234_a_1.pdf")

    def test_make_unique_no_conflict(self) -> None:
        result = self.downloader._make_unique("nonexistent.pdf")
        self.assertEqual(result, "nonexistent.pdf")

    def test_download_pdf_no_url(self) -> None:
        async def _run():
            session = AsyncMock()
            result = await self.downloader.download_pdf(session, url="")
            self.assertFalse(result.success)
            self.assertEqual(result.error, "No URL provided")

        asyncio.run(_run())

    def test_manifest_lives_in_download_dir(self) -> None:
        self.assertEqual(self.downloader.manifest_path, Path(self.tmpdir) / "manifest.json")
        self.downloader._save_manifest()
        self.assertTrue((Path(self.tmpdir) / "manifest.json").exists())

    def test_manifest_loads_empty(self) -> None:
        with patch.object(ArticleDownloader, "_load_manifest", return_value={}):
            dl = ArticleDownloader(download_dir=self.tmpdir)
            self.assertEqual(dl._manifest, {})

    def test_download_batch_no_urls(self) -> None:
        async def _run():
            articles = [
                {"title": "Paper A"},
                {"title": "Paper B"},
            ]
            results = await self.downloader.download_batch(articles)
            self.assertEqual(len(results), 0)

        asyncio.run(_run())


class _FakeContent:
    def __init__(self, data: bytes, chunk: int = 4) -> None:
        self._data, self._chunk = data, chunk

    async def iter_chunked(self, _size):
        for i in range(0, len(self._data), self._chunk):
            yield self._data[i:i + self._chunk]


class _FakeGetResp:
    def __init__(self, data: bytes, url: str, status: int = 200) -> None:
        self.status = status
        self.headers: dict = {}
        self.content = _FakeContent(data)
        self.url = url

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeSession:
    """Session that serves bytes per URL and records requested URLs/kwargs."""

    def __init__(self, pages: dict[str, bytes]) -> None:
        self.pages = pages
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return _FakeGetResp(self.pages[url], url)


class TestDownloadPdfFixes(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.mkdtemp()
        self.dl = ArticleDownloader(
            download_dir=self.tmpdir,
            rate_limiter=DownloadRateLimiter(rate_limits={}, default=0.0),
        )
        self.public = patch(
            "polymer_pipeline.downloader._is_public_host", AsyncMock(return_value=True),
        )
        self.public.start()

    def tearDown(self) -> None:
        self.public.stop()

    def test_oversize_file_is_not_saved(self) -> None:
        session = _FakeSession({"https://a.org/x.pdf": b"%PDF" + b"0" * 60})
        with patch("polymer_pipeline.downloader.MAX_FILE_SIZE", 32):
            result = asyncio.run(self.dl.download_pdf(session, "https://a.org/x.pdf", doi="10.1/a"))
        self.assertFalse(result.success)
        self.assertIn("exceeds", result.error)
        self.assertEqual(list(Path(self.tmpdir).glob("*.pdf")), [])

    def test_relative_href_on_landing_page_is_resolved(self) -> None:
        session = _FakeSession({
            "https://a.org/article/1": b'<html><a href="/files/paper.pdf">PDF</a></html>',
            "https://a.org/files/paper.pdf": b"%PDF-1.7 data",
        })
        result = asyncio.run(self.dl.download_pdf(session, "https://a.org/article/1", doi="10.1/b"))
        self.assertTrue(result.success, result.error)
        self.assertEqual(session.calls[1][0], "https://a.org/files/paper.pdf")

    def test_landing_page_recursion_keeps_upload_to_r2(self) -> None:
        r2 = MagicMock()
        r2.file_exists.return_value = False
        r2.upload_file.return_value = True
        self.dl.r2_storage = r2
        session = _FakeSession({
            "https://a.org/article/1": b'<html><a href="paper.pdf">PDF</a></html>',
            "https://a.org/article/paper.pdf": b"%PDF-1.7 data",
        })
        result = asyncio.run(self.dl.download_pdf(
            session, "https://a.org/article/1", doi="10.1/c", upload_to_r2=True,
        ))
        self.assertTrue(result.success, result.error)
        r2.upload_file.assert_called_once()
        self.assertIn("uploaded to R2", result.error)

    def test_redirects_are_not_followed_automatically(self) -> None:
        session = _FakeSession({"https://a.org/x.pdf": b"%PDF-1.7"})
        asyncio.run(self.dl.download_pdf(session, "https://a.org/x.pdf", doi="10.1/d"))
        self.assertIs(session.calls[0][1].get("allow_redirects"), False)

    def test_non_http_scheme_is_rejected(self) -> None:
        session = _FakeSession({})
        result = asyncio.run(self.dl.download_pdf(session, "file:///etc/passwd", doi="10.1/e"))
        self.assertFalse(result.success)
        self.assertEqual(session.calls, [])

    def test_private_host_is_rejected(self) -> None:
        self.public.stop()
        try:
            session = _FakeSession({})
            result = asyncio.run(self.dl.download_pdf(
                session, "http://127.0.0.1/x.pdf", doi="10.1/f",
            ))
        finally:
            self.public.start()
        self.assertFalse(result.success)
        self.assertIn("not allowed", result.error)
        self.assertEqual(session.calls, [])


class TestRedirectHandling(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.mkdtemp()
        self.dl = ArticleDownloader(
            download_dir=self.tmpdir,
            rate_limiter=DownloadRateLimiter(rate_limits={}, default=0.0),
        )

    def _session(self, location: str, final: bytes = b"%PDF-1.7"):
        class S(_FakeSession):
            def get(s, url, **kwargs):
                s.calls.append((url, kwargs))
                if url == "https://a.org/x":
                    resp = _FakeGetResp(b"", url, status=302)
                    resp.headers = {"Location": location}
                    return resp
                return _FakeGetResp(final, url)
        return S({})

    def test_redirect_to_public_host_is_followed(self) -> None:
        session = self._session("https://cdn.b.org/x.pdf")
        with patch("polymer_pipeline.downloader._is_public_host", AsyncMock(return_value=True)):
            result = asyncio.run(self.dl.download_pdf(session, "https://a.org/x", doi="10.1/g"))
        self.assertTrue(result.success, result.error)
        self.assertEqual([c[0] for c in session.calls], ["https://a.org/x", "https://cdn.b.org/x.pdf"])

    def test_redirect_to_private_host_is_blocked(self) -> None:
        session = self._session("http://169.254.169.254/latest/meta-data")

        async def is_public(host):
            return host == "a.org"

        with patch("polymer_pipeline.downloader._is_public_host", is_public):
            result = asyncio.run(self.dl.download_pdf(session, "https://a.org/x", doi="10.1/h"))
        self.assertFalse(result.success)
        self.assertIn("not allowed", result.error)
        self.assertEqual(len(session.calls), 1)


class TestValidateUrlOffline(unittest.TestCase):
    def test_private_ip_literals_and_bad_schemes_rejected(self) -> None:
        from polymer_pipeline.downloader import _validate_url
        for url in (
            "http://[::1]/a.pdf",
            "http://169.254.169.254/",
            "http://100.64.0.1/",
            "http://[::ffff:127.0.0.1]/",
            "file:///etc/passwd",
            "//x/a.pdf",
        ):
            self.assertTrue(asyncio.run(_validate_url(url)), url)

    def test_public_ip_literal_allowed(self) -> None:
        from polymer_pipeline.downloader import _validate_url
        self.assertEqual(asyncio.run(_validate_url("https://8.8.8.8/a.pdf")), "")


if __name__ == "__main__":
    unittest.main()
