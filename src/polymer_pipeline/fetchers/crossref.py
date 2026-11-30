from __future__ import annotations

import logging

from polymer_pipeline.cache import get_cached, make_cache_key, set_cache
from polymer_pipeline.http import PageFetcher, make_session
from polymer_pipeline.query_builder import build_crossref_query
from polymer_pipeline.rate_limiter import get_rate_limiter
from polymer_pipeline.settings import TOTAL_RESULTS_PER_QUERY, get_crossref_email

logger = logging.getLogger(__name__)

URL = "https://api.crossref.org/works"

CROSSREF_BATCH_SIZE = 100
CROSSREF_SLEEP = 0.1


def _strip_jats_tags(text: str) -> str:
    """Elimina tags JATS/XML del abstract."""
    import re
    if not text:
        return ""
    return re.sub(r"<[^>]+>", "", text).strip()


async def fetch_crossref(
    query: str,
    title_abs_only: bool = False,
    preserve_quotes: bool = False,
    max_results: int = TOTAL_RESULTS_PER_QUERY,
) -> list[dict]:
    cache_key = make_cache_key(
        "Crossref", query, title_abs_only=title_abs_only, preserve_quotes=preserve_quotes,
        max_results=max_results,
    )
    cached = get_cached(cache_key)
    if cached is not None:
        logger.info("[Crossref] Usando cache para: %s...", query[:60])
        return cached

    translated = build_crossref_query(query, preserve_quotes)

    headers = {
        "User-Agent": f"PolymerDataPipeline/1.0 (mailto:{get_crossref_email()})"
    }

    def build_params(start: int) -> dict:
        if title_abs_only:
            return {
                "query.bibliographic": translated,
                "rows": CROSSREF_BATCH_SIZE,
                "offset": start,
            }
        return {
            "query": translated,
            "rows": CROSSREF_BATCH_SIZE,
            "offset": start,
        }

    def extract_items(data: dict) -> list[dict]:
        items = data.get("message", {}).get("items", [])
        normalized = []
        for item in items:
            title = item.get("title", [""])[0] if item.get("title") else "Sin título"
            doi = item.get("DOI", "").lower().strip()
            container = item.get("container-title", [""])
            journal = container[0] if item.get("container-title") else "No disponible"

            authors = item.get("author", [])
            author = "Desconocido"
            if authors:
                given = authors[0].get("given", "")
                family = authors[0].get("family", "")
                author = f"{given} {family}".strip() or "Desconocido"

            year = ""
            for date_key in ("published-print", "published-online"):
                parts = (item.get(date_key) or {}).get("date-parts") or [[None]]
                first = parts[0][0] if parts and parts[0] else None
                if first:
                    year = str(first)
                    break

            abstract = _strip_jats_tags(item.get("abstract", ""))

            pdf_url = ""
            for link in item.get("link", []):
                ct = link.get("content-type", "")
                if "pdf" in ct.lower():
                    pdf_url = link.get("URL", "")
                    break

            normalized.append({
                "title": title,
                "author": author,
                "journal": journal,
                "year": year,
                "doi": doi,
                "source": "Crossref",
                "abstract": abstract,
                "pdf_url": pdf_url,
            })
        return normalized

    def extract_total(data: dict) -> int:
        return data.get("message", {}).get("total-results", 0)

    fetcher = PageFetcher(
        limiter=get_rate_limiter("Crossref"),
        url=URL,
        batch_size=CROSSREF_BATCH_SIZE,
        sleep_between=CROSSREF_SLEEP,
        total_limit=max_results,
        build_params=build_params,
        extract_items=extract_items,
        extract_total=extract_total,
        name="Crossref",
    )

    limiter = get_rate_limiter("Crossref")
    async with limiter:
        async with await make_session() as session:
            session.headers.update(headers)
            normalized = await fetcher.run(session)

    if fetcher.complete:
        set_cache(cache_key, normalized)
    else:
        logger.info("[Crossref] Resultado parcial, no se cachea: %s...", query[:60])
    return normalized
