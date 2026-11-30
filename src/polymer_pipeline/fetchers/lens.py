"""Fetcher de artículos desde Lens.org (async)."""

from __future__ import annotations

import asyncio
import logging

from polymer_pipeline.cache import get_cached, make_cache_key, set_cache
from polymer_pipeline.http import (
    MAX_RETRY_AFTER,
    _parse_retry_after,
    make_session,
    request_with_retry,
)
from polymer_pipeline.query_builder import build_lens_query
from polymer_pipeline.rate_limiter import get_rate_limiter
from polymer_pipeline.settings import get_lens_api_key

logger = logging.getLogger(__name__)

LENS_API_URL = "https://api.lens.org/scholarly/search"
LENS_MAX_SIZE = 1000


async def fetch_lens(
    query: str, max_results: int = 100, preserve_quotes: bool = False,
) -> list[dict]:
    """Obtiene artículos de Lens.org con vinculación papers-patentes."""
    cache_key = make_cache_key(
        "Lens", query, max_results=max_results, preserve_quotes=preserve_quotes,
    )
    cached = get_cached(cache_key)
    if cached is not None:
        logger.info("[Lens] Usando cache para: %s...", query[:60])
        return cached

    lens_api_key = get_lens_api_key()
    if not lens_api_key:
        logger.warning("[Lens] Saltando: No se configuró LENS_API_KEY en API_KEY.env")
        return []

    translated = build_lens_query(query, preserve_quotes)

    headers = {
        "Authorization": f"Bearer {lens_api_key}",
        "Content-Type": "application/json"
    }

    body = {
        "query": {
            "query_string": {
                "query": translated,
                "default_operator": "and"
            }
        },
        "size": min(max_results, LENS_MAX_SIZE),
        "include": [
            "lens_id", "title", "abstract", "authors", "year_published",
            "source", "external_ids", "scholarly_citations_count",
            "patent_citations_count", "open_access"
        ]
    }

    normalized: list[dict] = []
    complete = True

    limiter = get_rate_limiter("Lens")

    async with limiter:
        async with await make_session(timeout=30) as session:
            retries = 0
            max_retries = 3

            while len(normalized) < max_results:
                try:
                    resp = await request_with_retry(
                        session, "POST", LENS_API_URL, limiter=limiter,
                        json=body, headers=headers, max_retries=2,
                    )

                    if resp is None:
                        logger.warning("[Lens] Sin respuesta. Abortando.")
                        complete = False
                        break

                    if resp.status == 429:
                        retry_after = _parse_retry_after(
                            resp.headers.get("x-rate-limit-retry-after-seconds")
                        )
                        if retry_after is None:
                            retry_after = 10.0
                        await resp.release()
                        retries += 1
                        if retries > max_retries:
                            logger.warning("[Lens] Reintentos agotados. Abortando.")
                            complete = False
                            break
                        if retry_after > MAX_RETRY_AFTER:
                            logger.warning(
                                "[Lens] 429 pide esperar %.0fs (límite %.0fs). Abortando.",
                                retry_after, MAX_RETRY_AFTER,
                            )
                            complete = False
                            break
                        logger.info(
                            "[Lens] 429. Esperando %.0fs (intento %d/%d).",
                            retry_after, retries, max_retries,
                        )
                        await asyncio.sleep(retry_after)
                        continue

                    retries = 0

                    if resp.status != 200:
                        logger.error("[Lens] Error %d: %r", resp.status, (await resp.text())[:200])
                        complete = False
                        break

                    data = await resp.json()
                    results = data.get("data", [])
                    if not results:
                        break

                    for doc in results:
                        if not isinstance(doc, dict):
                            continue

                        title = doc.get("title") or "Sin título"
                        if isinstance(title, list):
                            title = title[0] if title else "Sin título"
                        abstract = doc.get("abstract", "")
                        if not isinstance(abstract, str):
                            abstract = ""

                        authors = doc.get("authors") or []
                        author = "Desconocido"
                        if authors:
                            first = authors[0]
                            if isinstance(first, dict):
                                fname = first.get('first_name', '')
                                lname = first.get('last_name', '')
                                author = f"{fname} {lname}".strip()
                            elif isinstance(first, str):
                                author = first
                            if not author:
                                author = "Desconocido"

                        source = doc.get("source", {})
                        if isinstance(source, dict):
                            journal = source.get("title", "No disponible")
                        else:
                            journal = str(source) if source else "No disponible"

                        yp = doc.get("year_published")
                        year = str(yp) if yp else ""

                        external_ids = doc.get("external_ids") or []
                        doi = ""
                        for eid in external_ids:
                            if isinstance(eid, dict) and eid.get("type") == "doi":
                                doi = (eid.get("value") or "").lower().strip()
                                break

                        pdf_url = ""
                        oa = doc.get("open_access") or {}
                        if isinstance(oa, dict):
                            locations = oa.get("locations") or {}
                            if isinstance(locations, dict):
                                pdf_urls = locations.get("pdf_urls") or []
                                if pdf_urls:
                                    pdf_url = pdf_urls[0]
                            elif isinstance(locations, list):
                                for loc in locations:
                                    if isinstance(loc, dict):
                                        url = loc.get("pdf_url", "") or ""
                                        if url:
                                            pdf_url = url
                                            break

                        normalized.append({
                            "title": title,
                            "author": author,
                            "journal": journal,
                            "year": year,
                            "doi": doi,
                            "source": "Lens",
                            "abstract": abstract,
                            "pdf_url": pdf_url,
                        })

                        if len(normalized) >= max_results:
                            break

                    # Paginación: actualizar body['from'] para siguiente batch
                    batch_size = body.get("size", min(max_results, LENS_MAX_SIZE))
                    body["from"] = body.get("from", 0) + batch_size

                    if len(results) < batch_size:
                        break

                except Exception as e:
                    logger.error("[Lens] Excepción: %s: %s", type(e).__name__, e)
                    complete = False
                    break

    logger.info("[Lens] %d resultados para: %s...", len(normalized), query[:60])

    if complete:
        set_cache(cache_key, normalized)
    else:
        logger.info("[Lens] Resultado parcial, no se cachea: %s...", query[:60])
    return normalized
