"""Streamlit UI tests for app.py using streamlit.testing.v1.AppTest.

Network is never touched: the search state makes no API calls and the
results state patches ``get_r2_status``. HOME points to a temp directory so
saved searches never touch the real ~/.polymer-pipeline.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import streamlit as st
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parent.parent / "app.py")


class _AppTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.home = tempfile.mkdtemp(prefix="polymer-apptest-")
        self._env = patch.dict(os.environ, {"HOME": self.home})
        self._env.start()
        st.cache_data.clear()

    def tearDown(self) -> None:
        self._env.stop()
        shutil.rmtree(self.home, ignore_errors=True)

    def _app(self) -> AppTest:
        return AppTest.from_file(APP, default_timeout=30)

    def _builder(self) -> AppTest:
        at = self._app().run()
        at.radio(key="search_mode").set_value("Constructor visual").run()
        self.assertFalse(at.exception)
        return at

    @staticmethod
    def _group_names(at: AppTest) -> list[str]:
        return [t.value for t in at.text_input if t.key and t.key.startswith("gname_")]

    @staticmethod
    def _group_terms(at: AppTest) -> list[str]:
        return [t.value for t in at.text_area if t.key and t.key.startswith("gterms_")]


class TestBuilderGroups(_AppTestCase):
    def test_added_group_stays_after_rerun(self) -> None:
        at = self._builder()
        next(b for b in at.button if b.label == "Agregar grupo").click().run()
        self.assertEqual(len(self._group_names(at)), 3)
        at.run()
        self.assertEqual(len(self._group_names(at)), 3)
        new_terms = [t for t in at.text_area if t.key and t.key.startswith("gterms_")][2]
        new_terms.input("nanoclay").run()
        self.assertEqual(len(self._group_names(at)), 3)
        self.assertEqual(self._group_terms(at)[2], "nanoclay")
        self.assertIn("(nanoclay)", at.code[0].value)

    def test_deleting_first_group_keeps_second_group_values(self) -> None:
        at = self._builder()
        [b for b in at.button if b.label == "Eliminar"][0].click().run()
        self.assertEqual(self._group_names(at), ["Grupo 2"])
        self.assertEqual(self._group_terms(at), ["barrier\npermeability"])

    def test_default_groups_unchanged(self) -> None:
        at = self._builder()
        self.assertEqual(self._group_names(at), ["Grupo 1", "Grupo 2"])
        self.assertEqual(
            at.code[0].value, "(polyester OR PET) AND (barrier OR permeability)",
        )

    def test_loading_saved_search_replaces_groups(self) -> None:
        presets_dir = Path(self.home) / ".polymer-pipeline"
        presets_dir.mkdir()
        (presets_dir / "searches.json").write_text(json.dumps({
            "nano": {"mode": "Constructor visual", "sources": ["Crossref"],
                     "max_results": 100, "bool_operator": "AND",
                     "groups": [{"name": "Nano", "terms": ["graphene"]}]},
        }), encoding="utf-8")
        at = self._builder()
        self.assertEqual(self._group_names(at), ["Grupo 1", "Grupo 2"])
        at.selectbox[0].set_value("nano").run()
        self.assertEqual(self._group_names(at), ["Nano"])
        self.assertEqual(self._group_terms(at), ["graphene"])


class TestFlashMessages(_AppTestCase):
    def test_save_message_is_shown_after_rerun(self) -> None:
        at = self._app().run()
        name_input = next(t for t in at.text_input if t.placeholder == "mi_busqueda")
        name_input.input("mia").run()
        next(b for b in at.button if b.label == "Guardar").click().run()
        self.assertIn("Guardado: mia", [s.value for s in at.success])
        saved = json.loads(
            (Path(self.home) / ".polymer-pipeline" / "searches.json").read_text("utf-8")
        )
        self.assertIn("mia", saved)


class TestShortcuts(_AppTestCase):
    def test_shortcuts_use_native_button_shortcuts(self) -> None:
        at = self._app().run()
        self.assertFalse(any("<script" in m.value for m in at.markdown))
        run_btn = next(b for b in at.button if b.label == "Ejecutar Pipeline")
        self.assertEqual(run_btn.proto.shortcut, "ctrl+enter")


_BASE = {"author": "Smith", "journal": "Polymer", "abstract": "", "pdf_url": "",
         "source": "Crossref", "level": "L1"}
ARTICLES = [
    {**_BASE, "title": "Old", "year": "2000", "doi": "10.1/a"},
    {**_BASE, "title": "New", "year": "2020", "doi": "10.1/b"},
    {**_BASE, "title": "No year", "year": "", "doi": "10.1/c"},
]


class TestResultsState(_AppTestCase):
    def _results(self, status=None) -> tuple[AppTest, MagicMock]:
        mock_status = MagicMock(return_value=status)
        self._p = patch("polymer_pipeline.r2_manage.get_r2_status", mock_status)
        self._p.start()
        self.addCleanup(self._p.stop)
        at = self._app()
        at.session_state["articles"] = [dict(a) for a in ARTICLES]
        at.run()
        self.assertFalse(at.exception, [e.value for e in at.exception])
        return at, mock_status

    def test_all_articles_visible_by_default(self) -> None:
        at, _ = self._results()
        self.assertTrue(any("Resultados (3 artículos)" in s.value for s in at.subheader))
        year_slider = next(s for s in at.slider if s.label == "Rango de años")
        self.assertEqual(tuple(year_slider.value), (2000, 2020))

    def test_unknown_year_can_be_excluded(self) -> None:
        at, _ = self._results()
        next(c for c in at.checkbox if c.label == "Incluir artículos sin año").uncheck().run()
        self.assertTrue(any("Resultados (2 artículos)" in s.value for s in at.subheader))

    def test_r2_status_is_cached_between_reruns(self) -> None:
        at, mock_status = self._results({"count": 1, "total_size_mb": 1.0})
        at.run()
        at.run()
        self.assertEqual(mock_status.call_count, 1)


if __name__ == "__main__":
    unittest.main()
