"""Tests for PubMed XML normalization (inline markup in titles/abstracts)."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from polymer_pipeline.fetchers import pubmed

XML = """<?xml version="1.0"?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation>
      <Article>
        <Journal><Title>J Polym</Title></Journal>
        <ArticleTitle><i>In situ</i> polymerized PET barrier films with H<sub>2</sub>O control</ArticleTitle>
        <Abstract>
          <AbstractText Label="BACKGROUND"><b>PET</b> is used for packaging.</AbstractText>
          <AbstractText>Permeability of O<sub>2</sub> decreased.</AbstractText>
        </Abstract>
      </Article>
    </MedlineCitation>
  </PubmedArticle>
</PubmedArticleSet>
"""


class _Resp:
    def __init__(self, status: int, json_data=None, text_data: str = "") -> None:
        self.status = status
        self._json, self._text = json_data, text_data

    async def json(self):
        return self._json

    async def text(self):
        return self._text


class TestPubMedInlineMarkup(unittest.TestCase):
    def _fetch(self) -> list[dict]:
        responses = [
            _Resp(200, {"esearchresult": {"idlist": ["1"]}}),
            _Resp(200, text_data=XML),
        ]
        with patch.object(pubmed, "get_cached", return_value=None), \
             patch.object(pubmed, "set_cache", MagicMock()), \
             patch.object(pubmed, "request_with_retry", AsyncMock(side_effect=responses)):
            return asyncio.run(pubmed.fetch_pubmed("(PET)"))

    def test_title_keeps_text_inside_and_after_markup(self) -> None:
        [article] = self._fetch()
        self.assertEqual(
            article["title"], "In situ polymerized PET barrier films with H2O control",
        )

    def test_abstract_keeps_text_inside_and_after_markup(self) -> None:
        [article] = self._fetch()
        self.assertEqual(
            article["abstract"], "PET is used for packaging. Permeability of O2 decreased.",
        )

    def test_article_with_markup_passes_relevance_filter(self) -> None:
        from polymer_pipeline.filters import passes_filter

        [article] = self._fetch()
        self.assertTrue(passes_filter(article, "L3"))


if __name__ == "__main__":
    unittest.main()
