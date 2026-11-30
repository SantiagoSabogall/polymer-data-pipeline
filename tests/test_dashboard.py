"""Tests for escaping in the static HTML dashboard."""

from __future__ import annotations

import json
import re
import unittest

from polymer_pipeline.dashboard import generate_dashboard


def _article(**overrides) -> dict:
    art = {
        "title": "Paper", "author": "A", "journal": "J", "year": "2024",
        "doi": "10.1/a", "source": "Crossref", "abstract": "", "pdf_url": "",
        "level": "L1",
    }
    art.update(overrides)
    return art


class TestDashboardEscaping(unittest.TestCase):
    def test_dashboard_renders_and_is_utf8_encodable(self) -> None:
        html = generate_dashboard([_article(pdf_url="https://a.org/x.pdf")])
        self.assertIn("<style>", html)
        html.encode("utf-8")  # sin surrogates sueltos (el CLI escribe en UTF-8)
    def test_script_breakout_in_title_is_neutralized(self) -> None:
        payload = "</script><script>alert(1)</script>"
        html = generate_dashboard([_article(title=payload)])
        self.assertNotIn(payload, html)
        self.assertNotIn("<script>alert(1)", html)
        self.assertNotIn("</script><", html.split("const dataset = ", 1)[1].split("\n", 1)[0])

    def test_embedded_json_round_trips(self) -> None:
        art = _article(title="A <b> & 'c' </script>", abstract="x\u2028y")
        html = generate_dashboard([art])
        line = html.split("const dataset = ", 1)[1].split("\n", 1)[0].rstrip().rstrip(";")
        self.assertEqual(json.loads(line), [art])

    def test_pdf_link_only_for_http_urls_and_escaped(self) -> None:
        html = generate_dashboard([_article()])
        self.assertIn("_safeUrl(item.pdf_url)", html)
        self.assertNotRegex(html, re.escape('href="${item.pdf_url}"'))
        self.assertRegex(html, r"/\^https\?:\\/\\//i")


if __name__ == "__main__":
    unittest.main()
