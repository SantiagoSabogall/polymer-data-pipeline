"""Lógica de negocio compartida entre CLI y Streamlit (async).

Extrae la orquestación del pipeline en funciones async que cualquier
interfaz (CLI, Streamlit, FastAPI) puede llamar con asyncio.run().
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Callable

from polymer_pipeline.dict import LEVEL_FILTER_RULES, SEARCH_QUERIES
from polymer_pipeline.downloader import ArticleDownloader, DownloadResult
from polymer_pipeline.fetchers import (
    fetch_crossref,
    fetch_elsevier,
    fetch_lens,
    fetch_mdpi,
    fetch_openalex,
    fetch_pubmed,
    fetch_semantic_scholar,
    fetch_springer,
)
from polymer_pipeline.filters import passes_filter
from polymer_pipeline.settings import TOTAL_RESULTS_PER_QUERY

logger = logging.getLogger(__name__)

ENABLE_SEMANTIC_SCHOLAR = True

_FETCHER_MAP: dict[str, tuple[Callable, tuple, dict]] = {
    "Crossref":        (fetch_crossref,        (),    {}),
    "Springer":        (fetch_springer,        (),    {}),
    "Elsevier":        (fetch_elsevier,        (),    {}),
    "PubMed":          (fetch_pubmed,          (),    {}),
    "OpenAlex":        (fetch_openalex,        (),    {}),
    "MDPI":            (fetch_mdpi,            (),    {}),
    "SemanticScholar": (fetch_semantic_scholar, (),   {}),
    "Lens":            (fetch_lens,            (),    {}),
}

_FETCHERS_WITH_MAX_RESULTS = {
    "Crossref", "Springer", "Elsevier", "PubMed", "OpenAlex", "MDPI", "SemanticScholar", "Lens",
}
_FETCHERS_WITH_TITLE_ABS_ONLY = {"Crossref", "OpenAlex", "MDPI"}


def _build_fetcher_specs(
    query: str,
    sources: list[str] | None = None,
    max_results: int = TOTAL_RESULTS_PER_QUERY,
    title_abs_only: bool = False,
    preserve_quotes: bool = False,
) -> list[tuple[Callable, tuple, dict]]:
    """Devuelve las specs (fn, args, kwargs) de los fetchers solicitados."""
    specs = []
    for name, (fn, args, kwargs) in _FETCHER_MAP.items():
        if sources and name not in sources:
            continue
        if name == "SemanticScholar" and not ENABLE_SEMANTIC_SCHOLAR:
            continue
        final_kwargs = dict(kwargs)
        if name in _FETCHERS_WITH_MAX_RESULTS:
            final_kwargs["max_results"] = max_results
        if name in _FETCHERS_WITH_TITLE_ABS_ONLY:
            final_kwargs["title_abs_only"] = title_abs_only
        if preserve_quotes:
            final_kwargs["preserve_quotes"] = True
        specs.append((fn, (query,) + args, final_kwargs))
    return specs


async def _fetch_task(
    level: str,
    query: str,
    fn: Callable,
    args: tuple,
    kwargs: dict,
) -> dict:
    """Ejecuta un fetcher individual de forma asíncrona."""
    name = fn.__name__
    t0 = time.monotonic()
    try:
        articles = await fn(*args, **kwargs)
        elapsed = time.monotonic() - t0
        logger.info("[%s] Terminado en %.1fs -> %d artículos.", name, elapsed, len(articles))
        return {"level": level, "query": query, "source": name, "ok": True, "articles": articles}
    except Exception as e:
        elapsed = time.monotonic() - t0
        logger.error("[Error] %s falló tras %.1fs: %s", name, elapsed, e)
        return {"level": level, "query": query, "source": name, "ok": False, "articles": []}


async def _collect(
    tasks: list[tuple],
    progress_callback: Callable | None = None,
) -> dict:
    """Ejecuta todas las tareas en paralelo con asyncio.gather."""
    results_by_query: dict = {}
    total = len(tasks)
    completed = 0

    async_tasks = [
        asyncio.create_task(_fetch_task(*t))
        for t in tasks
    ]

    for coro in asyncio.as_completed(async_tasks):
        result = await coro
        key = (result["level"], result["query"])
        results_by_query.setdefault(key, []).append(result)
        completed += 1
        if progress_callback:
            progress_callback(completed, total, result["source"])

    return results_by_query


def _normalize_title(title: str | None) -> str:
    """Lowercase a title and drop punctuation and repeated whitespace for dedupe."""
    if not title:
        return ""
    words = re.findall(r"\w+", title.casefold())
    return " ".join(words)


def _dedupe(
    results_by_query: dict,
    queries: dict[str, list[str]],
    filter_rules: dict[str, list[list[str]]] | None = None,
    title_abs_only: bool = False,
) -> list[dict]:
    """Filtra y deduplica artículos de las queries dadas."""
    seen_dois: set[str] = set()
    seen_titles: set[str] = set()
    # Normalized title -> index in all_articles of a kept record without DOI.
    doi_less_index: dict[str, int] = {}
    all_articles: list[dict] = []

    for level, level_queries in queries.items():
        for q in level_queries:
            combined_raw: list[dict] = []
            for result in results_by_query.get((level, q), []):
                combined_raw.extend(result["articles"])

            for art in combined_raw:
                if not passes_filter(art, level, filter_rules, title_abs_only=title_abs_only):
                    continue

                doi = art.get("doi", "")
                title = _normalize_title(art.get("title"))

                if doi:
                    if doi in seen_dois:
                        continue
                    seen_dois.add(doi)
                    if title and title in doi_less_index:
                        # Replace the earlier DOI-less copy, keeping its level.
                        idx = doi_less_index.pop(title)
                        art["level"] = all_articles[idx]["level"]
                        all_articles[idx] = art
                        continue
                    if title:
                        seen_titles.add(title)
                    art["level"] = level
                    all_articles.append(art)
                elif title not in seen_titles:
                    seen_titles.add(title)
                    doi_less_index[title] = len(all_articles)
                    art["level"] = level
                    all_articles.append(art)

    return all_articles


async def run_pipeline(
    levels: list[str] | None = None,
    sources: list[str] | None = None,
    max_results: int = 250,
    progress_callback: Callable | None = None,
    custom_queries: dict[str, list[str]] | None = None,
    custom_filter_rules: dict[str, list[list[str]]] | None = None,
) -> list[dict]:
    """Ejecuta el pipeline completo de forma asíncrona.

    Args:
        levels: Lista de niveles a ejecutar (default: todos).
        sources: Lista de fuentes API a usar (default: todas).
        max_results: Máximo de resultados por query por fuente.
        progress_callback: fn(completed, total, source_name) para progreso.
        custom_queries: Queries personalizadas {level: [query_strings]}.
        custom_filter_rules: Reglas de filtro personalizadas {level: [groups]}.

    Returns:
        Lista de artículos normalizados, filtrados y deduplicados.
    """
    title_abs_only = bool(custom_queries)
    preserve_quotes = bool(custom_queries)

    if custom_queries:
        queries = custom_queries
    elif levels:
        queries = {k: v for k, v in SEARCH_QUERIES.items() if k in levels}
    else:
        queries = dict(SEARCH_QUERIES)

    if custom_filter_rules is not None:
        filter_rules = dict(custom_filter_rules)
    else:
        filter_rules = {k: v for k, v in LEVEL_FILTER_RULES.items() if k in queries}

    # Niveles sin reglas explícitas: en búsqueda libre se derivan de la query;
    # en presets quedan sin filtro de título. Una lista vacía explícita
    # (``{"custom": []}``) significa "sin filtro" y se respeta tal cual.
    missing_levels = [lvl for lvl in queries if lvl not in filter_rules]
    for level in missing_levels:
        filter_rules[level] = []

    if title_abs_only and custom_queries:
        from polymer_pipeline.query_builder import parse_boolean_query

        for lvl in missing_levels:
            qs = queries[lvl]
            combined_groups: list[list[str]] = []
            for q in qs:
                groups = parse_boolean_query(q)
                for g in groups:
                    cleaned = [t.strip('"').strip("'") for t in g if t.strip('"').strip("'")]
                    if cleaned:
                        combined_groups.append(cleaned)
            if combined_groups:
                filter_rules[lvl] = combined_groups
            elif qs and qs[0].strip():
                raw = qs[0].strip().strip('"').strip("'")
                if raw and " AND " not in qs[0] and " OR " not in qs[0]:
                    filter_rules[lvl] = [[raw]]

    tasks: list[tuple] = []
    for level, level_queries in queries.items():
        for q in level_queries:
            for fn, args, kwargs in _build_fetcher_specs(
                q, sources, max_results, title_abs_only, preserve_quotes,
            ):
                tasks.append((level, q, fn, args, kwargs))

    logger.info("[Pipeline] %d tareas a ejecutar", len(tasks))

    results_by_query = await _collect(tasks, progress_callback)

    articles = _dedupe(results_by_query, queries, filter_rules, title_abs_only=title_abs_only)
    logger.info("[Pipeline] %d artículos únicos después de filtrado", len(articles))

    return articles


def filter_articles(
    articles: list[dict],
    query: str = "",
    year_range: tuple[int, int] | None = None,
    sources: list[str] | None = None,
    levels: list[str] | None = None,
    include_unknown_year: bool = False,
) -> list[dict]:
    """Filtra artículos según criterios del usuario (post-pipeline).

    Con ``include_unknown_year=True`` los artículos sin año válido pasan el
    filtro de años; por defecto se descartan cuando hay ``year_range``.
    """
    result = articles

    if query:
        q = query.lower()
        result = [
            a for a in result
            if q in a.get("title", "").lower()
            or q in a.get("author", "").lower()
            or q in a.get("doi", "").lower()
            or q in a.get("journal", "").lower()
        ]

    if year_range:
        y_min, y_max = year_range
        result = [
            a for a in result
            if (_safe_year(a) and y_min <= _safe_year(a) <= y_max)
            or (include_unknown_year and not _safe_year(a))
        ]

    if sources:
        result = [a for a in result if a.get("source") in sources]

    if levels:
        result = [a for a in result if a.get("level") in levels]

    return result


def _safe_year(article: dict) -> int | None:
    try:
        return int(article.get("year", ""))
    except (ValueError, TypeError):
        return None


def compute_quality_metrics(articles: list[dict]) -> dict:
    """Calcula métricas de calidad de datos."""
    total = len(articles)
    if total == 0:
        return {"total": 0, "with_doi": 0, "with_abstract": 0, "with_pdf": 0,
                "unknown_author": 0, "unknown_journal": 0}
    return {
        "total": total,
        "with_doi": sum(1 for a in articles if a.get("doi")),
        "with_abstract": sum(1 for a in articles if a.get("abstract")),
        "with_pdf": sum(1 for a in articles if a.get("pdf_url")),
        "unknown_author": sum(1 for a in articles if a.get("author") == "Desconocido"),
        "unknown_journal": sum(
            1 for a in articles
            if a.get("journal") in ("No disponible", "Desconocido")
        ),
    }


async def download_pdfs(
    articles: list[dict],
    max_concurrent: int = 3,
    progress_callback: Callable[[int, int, str, str], None] | None = None,
) -> list[DownloadResult]:
    """Descarga PDFs de artículos open-access de forma asíncrona.

    Args:
        articles: Lista de artículos (deben tener campo ``pdf_url``).
        max_concurrent: Descargas simultáneas máximo.
        progress_callback: fn(completed, total, filename, status) para progreso.

    Returns:
        Lista de ``DownloadResult`` con el resultado de cada descarga.
    """
    downloader = ArticleDownloader(max_concurrent=max_concurrent)
    return await downloader.download_batch(articles, progress_callback=progress_callback)


async def download_and_upload_pdfs(
    articles: list[dict],
    max_concurrent: int = 3,
    progress_callback: Callable[[int, int, str, str], None] | None = None,
) -> dict:
    """Descarga PDFs y los sube a Cloudflare R2.

    Args:
        articles: Lista de artículos (deben tener campo ``pdf_url``).
        max_concurrent: Descargas simultáneas máximo.
        progress_callback: fn(completed, total, filename, status) para progreso.

    Returns:
        Dict con {results, uploaded, skipped, failed}.
    """
    from polymer_pipeline.r2_storage import get_r2_client

    r2 = get_r2_client()
    if not r2:
        logger.warning("[Core] R2 no configurado, descargando solo a local")
        results = await download_pdfs(articles, max_concurrent)
        return {
            "results": results,
            "uploaded": 0,
            "skipped": 0,
            "failed": sum(1 for r in results if not r.success),
            "total": len(results),
        }

    downloader = ArticleDownloader(max_concurrent=max_concurrent, r2_storage=r2)
    results = await downloader.download_batch(
        articles, upload_to_r2=True, progress_callback=progress_callback,
    )

    uploaded = sum(1 for r in results if r.success and "uploaded to R2" in r.error)
    skipped = sum(1 for r in results if r.success and "Already exists in R2" in r.error)
    failed = sum(1 for r in results if not r.success)

    return {
        "results": results,
        "uploaded": uploaded,
        "skipped": skipped,
        "failed": failed,
        "total": len(results),
    }
