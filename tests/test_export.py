"""Tests for CSV and BibTeX export escaping."""

from __future__ import annotations

import csv
import io
import unittest

from polymer_pipeline.export import _bibtex_string, _csv_string


class TestBibtexEscaping(unittest.TestCase):
    def test_latex_special_characters_are_escaped(self) -> None:
        bib = _bibtex_string([{
            "title": r"100% PET_film #1 costs $5 & a\b ~x^2 {y}",
            "author": "O'Neil_J", "journal": "J. Pol & Sci", "year": "2024",
            "doi": "10.1/a_b", "source": "Crossref",
        }])
        title_line = next(l for l in bib.splitlines() if l.strip().startswith("title"))
        self.assertIn(r"100\% PET\_film \#1 costs \$5 \& a\textbackslash{}b", title_line)
        self.assertIn(r"\textasciitilde{}x\textasciicircum{}2 \{y\}", title_line)
        self.assertIn(r"author = {O'Neil\_J}", bib)
        self.assertIn(r"journal = {J. Pol \& Sci}", bib)
        # DOI is kept verbatim (it is an identifier, not text).
        self.assertIn("doi = {10.1/a_b}", bib)

    def test_missing_or_empty_year_uses_nodate_in_key(self) -> None:
        bib = _bibtex_string([
            {"title": "A", "year": "", "source": "Crossref"},
            {"title": "B", "source": "Crossref"},
            {"title": "C", "year": None, "source": "Crossref"},
        ])
        self.assertIn("@article{Cro_nodate_1,", bib)
        self.assertIn("@article{Cro_nodate_2,", bib)
        self.assertIn("@article{Cro_nodate_3,", bib)
        self.assertNotIn("Cro__", bib)

    def test_none_fields_do_not_crash(self) -> None:
        bib = _bibtex_string([{"title": None, "author": None, "journal": None,
                               "year": "2020", "source": "PubMed"}])
        self.assertIn("@article{Pub_2020_1,", bib)

    def test_plain_entry_unchanged(self) -> None:
        bib = _bibtex_string([{
            "title": "PET barrier films", "author": "Smith", "journal": "Polymer",
            "year": "2021", "doi": "10.1/x", "source": "Springer",
        }])
        self.assertEqual(
            bib,
            "@article{Spr_2021_1,\n  title = {PET barrier films},\n  author = {Smith},\n"
            "  journal = {Polymer},\n  year = {2021},\n  doi = {10.1/x},\n"
            "  source = {Springer}\n}\n",
        )


class TestCsvFormulaInjection(unittest.TestCase):
    def _rows(self, articles: list[dict]) -> list[dict]:
        return list(csv.DictReader(io.StringIO(_csv_string(articles))))

    def test_formula_prefixes_are_neutralized(self) -> None:
        rows = self._rows([
            {"title": "=HYPERLINK(\"http://x\")", "author": "+cmd", "journal": "@SUM(A1)",
             "doi": "-2+3", "source": "\tTab", "pdf_url": "\rcr"},
        ])
        r = rows[0]
        self.assertEqual(r["title"], "'=HYPERLINK(\"http://x\")")
        self.assertEqual(r["author"], "'+cmd")
        self.assertEqual(r["journal"], "'@SUM(A1)")
        self.assertEqual(r["doi"], "'-2+3")
        self.assertEqual(r["source"], "'\tTab")
        self.assertEqual(r["pdf_url"], "'\rcr")

    def test_normal_values_unchanged(self) -> None:
        art = {"level": "L1", "title": "PET films", "author": "Smith", "journal": "Polymer",
               "year": "2021", "doi": "10.1/x", "source": "Springer",
               "pdf_url": "https://x.org/a.pdf"}
        self.assertEqual(self._rows([art])[0], art)

    def test_header_unchanged(self) -> None:
        header = _csv_string([{"title": "A"}]).splitlines()[0]
        self.assertEqual(header, "level,title,author,journal,year,doi,source,pdf_url")


if __name__ == "__main__":
    unittest.main()
