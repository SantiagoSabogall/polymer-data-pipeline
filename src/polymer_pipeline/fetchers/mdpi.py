"""Fetcher de artículos MDPI a través de la API OpenAlex (async)."""

from __future__ import annotations

import logging

from polymer_pipeline.cache import get_cached, make_cache_key, set_cache
from polymer_pipeline.fetchers.openalex_base import paginated_fetch
from polymer_pipeline.query_builder import build_openalex_query
from polymer_pipeline.settings import get_openalex_api_key, get_openalex_email

logger = logging.getLogger(__name__)

MDPI_PUBLISHER_ID = "https://openalex.org/P4310310987"
MDPI_SLEEP = 0.2


async def fetch_mdpi(
    query: str,
    max_results: int = 100,
    sleep: float = 0.2,
    mailto: str | None = None,
    api_key: str | None = None,
    title_abs_only: bool = False,
    preserve_quotes: bool = False,
) -> list[dict]:
    """Fetch MDPI articles via OpenAlex with publisher filter."""
    cache_key = make_cache_key(
        "MDPI", query, max_results=max_results,
        title_abs_only=title_abs_only, preserve_quotes=preserve_quotes,
    )
    cached = get_cached(cache_key)
    if cached is not None:
        logger.info("[MDPI] Usando cache para: %s...", query[:60])
        return cached

    translated = build_openalex_query(query, preserve_quotes)

    resolved_mailto = mailto or get_openalex_email()
    resolved_api_key = api_key or get_openalex_api_key()

    normalized, complete = await paginated_fetch(
        query=translated,
        max_results=max_results,
        sleep=sleep or MDPI_SLEEP,
        mailto=resolved_mailto,
        api_key=resolved_api_key,
        source_label="MDPI",
        title_abs_only=title_abs_only,
        extra_params={
            "filter": (
                "primary_location.source.host_organization:"
                f"{MDPI_PUBLISHER_ID}"
            ),
        },
    )

    logger.info(
        "[MDPI] %d resultados para: %s... (completo=%s)",
        len(normalized), query[:60], complete,
    )

    if complete:
        set_cache(cache_key, normalized)
    else:
        logger.info(
            "[MDPI] Resultado parcial, no se cachea: %s...",
            query[:60],
        )

    return normalized
