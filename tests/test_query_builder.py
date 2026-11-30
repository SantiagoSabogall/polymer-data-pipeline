"""Tests de query_builder y de la fuente de verdad dict.py.

Se ejecutan con unittest (stdlib), sin dependencias externas::

    python -m unittest tests.test_query_builder -v
"""

from __future__ import annotations

import unittest

from polymer_pipeline.dict import (
    POLYESTER_TERMS,
    SEARCH_QUERIES,
    A,
    B,
    D,
    E_additives,
    E_blends,
)
from polymer_pipeline.query_builder import (
    build_crossref_query,
    build_elsevier_query,
    build_europepmc_query,
    build_openalex_query,
    build_pubmed_query,
    build_query,
    build_semanticscholar_query,
    build_springer_query,
    parse_boolean_query,
)


class TestDictCleanTerms(unittest.TestCase):
    """Los términos de dict.py deben estar limpios (sin wildcards)."""

    def test_no_wildcards_in_term_lists(self) -> None:
        for terms in (
            POLYESTER_TERMS,
        ):
            for term in terms:
                with self.subTest(term=term):
                    self.assertNotIn("*", term)

    def test_derived_fragments_consume_the_lists(self) -> None:
        self.assertIn("polyester", A)
        self.assertNotIn("polyester*", A)
        self.assertIn("barrier", B)
        self.assertIn("blend", E_blends)
        self.assertIn("additive", E_additives)
        self.assertIn("PBAT", D)

    def test_search_queries_are_generic_boolean(self) -> None:
        for queries in SEARCH_QUERIES.values():
            for query in queries:
                with self.subTest(query=query):
                    self.assertIn(" AND ", query)
                    self.assertTrue(query.startswith("("))


class TestParseBooleanQuery(unittest.TestCase):
    def test_builder_or_filter_rules_accept_any_term(self) -> None:
        from polymer_pipeline.dict import build_filter_rules
        from polymer_pipeline.filters import passes_filter

        groups = [
            {"name": "M", "terms": ["polyester", "PET"]},
            {"name": "P", "terms": ["barrier", "permeability"]},
        ]
        art = {"title": "Barrier films", "abstract": "", "source": "Crossref"}
        or_rules = {"custom": build_filter_rules(groups, "OR")}
        and_rules = {"custom": build_filter_rules(groups, "AND")}
        self.assertEqual(or_rules["custom"], [["polyester", "PET", "barrier", "permeability"]])
        self.assertTrue(passes_filter(art, "custom", or_rules, title_abs_only=True))
        self.assertFalse(passes_filter(art, "custom", and_rules, title_abs_only=True))

    def test_parses_groups_and_terms(self) -> None:
        query = '(a OR "b c" OR d) AND (e OR f)'
        self.assertEqual(parse_boolean_query(query), [["a", "b c", "d"], ["e", "f"]])

    def test_empty_or_none_returns_empty(self) -> None:
        self.assertEqual(parse_boolean_query(""), [])
        self.assertEqual(parse_boolean_query(None), [])  # type: ignore[arg-type]

    def test_or_between_groups_merges_into_one_group(self) -> None:
        query = "(polyester OR PET) OR (barrier OR permeability)"
        self.assertEqual(
            parse_boolean_query(query),
            [["polyester", "PET", "barrier", "permeability"]],
        )

    def test_or_between_groups_renders_without_stray_parentheses(self) -> None:
        query = "(polyester OR PET) OR (barrier OR permeability)"
        result = build_pubmed_query(query)
        self.assertNotIn("PET)", result)
        self.assertNotIn("(barrier[", result)
        self.assertEqual(
            result,
            "(polyester[Title/Abstract] OR PET[Title/Abstract] OR "
            "barrier[Title/Abstract] OR permeability[Title/Abstract])",
        )

    def test_mixed_and_or_distributes_to_cnf(self) -> None:
        query = "((a AND b) OR c) AND (d)"
        self.assertEqual(parse_boolean_query(query), [["a", "c"], ["b", "c"], ["d"]])

    def test_parentheses_inside_terms_are_kept(self) -> None:
        query = "(poly(lactic acid) OR PLA) AND (barrier)"
        self.assertEqual(
            parse_boolean_query(query), [["poly(lactic acid)", "PLA"], ["barrier"]],
        )

    def test_quoted_terms_with_operators_inside(self) -> None:
        query = '("barrier AND film" OR PET)'
        self.assertEqual(parse_boolean_query(query), [["barrier AND film", "PET"]])
        self.assertEqual(
            parse_boolean_query(query, preserve_quotes=True),
            [['"barrier AND film"', "PET"]],
        )

    def test_unparenthesized_multiword_term(self) -> None:
        query = "(PLA OR PHB) AND (food packaging)"
        self.assertEqual(parse_boolean_query(query), [["PLA", "PHB"], ["food packaging"]])

    def test_unbalanced_parentheses_return_empty(self) -> None:
        self.assertEqual(parse_boolean_query("(a OR b"), [])

    def test_preset_queries_parse_into_their_groups(self) -> None:
        from polymer_pipeline.dict import LEVELS
        for level in LEVELS:
            with self.subTest(level=level["key"]):
                groups = parse_boolean_query(level["queries"][0])
                self.assertEqual(len(groups), 3)
                self.assertEqual(
                    [sorted(g) for g in groups],
                    [sorted(rule) for rule in level["filter_rules"]],
                )


class TestCrossrefBuilder(unittest.TestCase):
    def test_adds_wildcards_to_single_words(self) -> None:
        query = "(polyester OR PET) AND (barrier)"
        expected = "(polyester* OR PET*) AND (barrier*)"
        self.assertEqual(build_crossref_query(query), expected)

    def test_keeps_phrases_quoted(self) -> None:
        query = '("high barrier")'
        self.assertEqual(build_crossref_query(query), '("high barrier")')


class TestOpenAlexBuilder(unittest.TestCase):
    def test_no_wildcards(self) -> None:
        query = "(polyester OR PET) AND (barrier)"
        expected = "(polyester OR PET) AND (barrier)"
        self.assertEqual(build_openalex_query(query), expected)
        self.assertNotIn("*", build_openalex_query(query))

    def test_quotes_phrases_and_parenthesized_terms(self) -> None:
        query = '("polyethylene terephthalate" OR "poly(ethylene terephthalate)")'
        result = build_openalex_query(query)
        self.assertIn('"polyethylene terephthalate"', result)
        self.assertIn('"poly(ethylene terephthalate)"', result)


class TestPubMedBuilder(unittest.TestCase):
    def test_adds_title_abstract_field(self) -> None:
        query = "(polyester OR PET) AND (blend)"
        expected = (
            "(polyester[Title/Abstract] OR PET[Title/Abstract]) "
            "AND (blend[Title/Abstract])"
        )
        self.assertEqual(build_pubmed_query(query), expected)

    def test_phrases_with_field(self) -> None:
        query = '("high barrier")'
        self.assertEqual(build_pubmed_query(query), '("high barrier"[Title/Abstract])')


class TestSpringerAndElsevierBuilders(unittest.TestCase):
    def test_springer_keeps_boolean_syntax(self) -> None:
        query = "(polyester OR PET) AND (blend)"
        self.assertEqual(build_springer_query(query), query)

    def test_elsevier_uses_title_abs_key(self) -> None:
        query = "(polyester OR PET) AND (blend)"
        expected = (
            "(TITLE-ABS-KEY(polyester) OR TITLE-ABS-KEY(PET)) "
            "AND (TITLE-ABS-KEY(blend))"
        )
        self.assertEqual(build_elsevier_query(query), expected)


class TestPreparedBuilders(unittest.TestCase):
    def test_semanticscholar_and_europepmc_are_implemented(self) -> None:
        query = "(polyester) AND (barrier)"
        self.assertIn("polyester", build_semanticscholar_query(query))
        self.assertIn("TITLE_ABS:", build_europepmc_query(query))


class TestBuildQueryRegistry(unittest.TestCase):
    def test_known_source_uses_its_builder(self) -> None:
        query = "(polyester)"
        self.assertEqual(build_query("PubMed", query), build_pubmed_query(query))
        self.assertEqual(build_query("OpenAlex", query), build_openalex_query(query))

    def test_unknown_source_returns_query_untouched(self) -> None:
        query = "(polyester)"
        self.assertEqual(build_query("FutureAPI", query), query)


class TestDegradation(unittest.TestCase):
    def test_empty_query_returns_original(self) -> None:
        query = ""
        self.assertEqual(build_openalex_query(query), query)

    def test_free_text_degrades_to_safe_phrase(self) -> None:
        query = "just free text, no structure"
        result = build_openalex_query(query)
        self.assertIn(query, result)
        self.assertNotIn("*", result)
        self.assertEqual(result.count('"'), 2)  # entrecomillado equilibrado


if __name__ == "__main__":
    unittest.main()
