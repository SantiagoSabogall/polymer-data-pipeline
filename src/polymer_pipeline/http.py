"""Helpers HTTP reutilizables asíncronos con aiohttp.

Reemplaza el módulo sync basado en requests con una versión async
que soporta rate limiting, retry con backoff+jitter, y manejo
de headers de rate limit por API.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import asyncio
import logging
import random
from collections.abc import Callable
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import aiohttp
from aiohttp import ClientTimeout, TCPConnector

if TYPE_CHECKING:
    from polymer_pipeline.rate_limiter import RateLimiter

logger = logging.getLogger(__name__)

# ── Backoff con jitter ─────────────────────────────────────────────────


def _backoff_with_jitter(attempt: int, max_wait: float = 60.0) -> float:
    """Calcula tiempo de espera con backoff exponencial + jitter."""
    base = min(2 ** attempt, max_wait)
    jitter = random.uniform(0, 1)
    return base + jitter


# ── Request con retry ──────────────────────────────────────────────────

#: Espera máxima (s) que se acepta por un 429. Si el servidor pide más
#: (p. ej. cuota diaria agotada), se devuelve el 429 al llamador en vez de
#: bloquear la ejecución durante horas.
MAX_RETRY_AFTER: float = 60.0


def _parse_retry_after(value: str | None) -> float | None:
    """Interpreta ``Retry-After`` en segundos o como fecha HTTP."""
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


async def request_with_retry(
    session: aiohttp.ClientSession,
    method: str,
    url: str,
    max_retries: int = 5,
    max_retry_after: float = MAX_RETRY_AFTER,
    limiter: "RateLimiter | None" = None,
    **kwargs,
) -> aiohttp.ClientResponse | None:
    """Realiza una petición HTTP con retry, backoff+jitter y manejo de 429/5xx.

    Un 429 se reintenta solo si la espera pedida no supera ``max_retry_after``.
    Si la supera, o si es el último intento, se devuelve la respuesta 429 para
    que el llamador decida (abortar, marcar resultado parcial, etc.).

    Returns:
        ClientResponse si éxito o 429 no reintentable; None si se agotaron
        los reintentos por errores 5xx.
    """
    for attempt in range(max_retries):
        try:
            if limiter is not None:
                await limiter.acquire()
            resp = await session.request(method, url, **kwargs)

            # ── 429: Too Many Requests ──────────────────────────
            if resp.status == 429:
                wait = _parse_retry_after(resp.headers.get("Retry-After"))
                server_asked = wait is not None
                if wait is None:
                    wait = min(_backoff_with_jitter(attempt), max_retry_after)

                remaining = resp.headers.get("X-RateLimit-Remaining")
                reset = resp.headers.get("X-RateLimit-Reset")
                if (server_asked and wait > max_retry_after) or attempt == max_retries - 1:
                    logger.warning(
                        "[HTTP] 429 en %s (intento %d/%d). Retry-After=%s excede el"
                        " límite o no quedan intentos; se devuelve al llamador"
                        " (Remaining=%s, Reset=%s)",
                        url[:60], attempt + 1, max_retries,
                        resp.headers.get("Retry-After"), remaining, reset,
                    )
                    return resp

                logger.warning(
                    "[HTTP] 429 en %s (intento %d/%d). Esperando %.1fs"
                    " (Remaining=%s, Reset=%s)",
                    url[:60], attempt + 1, max_retries, wait, remaining, reset,
                )
                await resp.release()
                await asyncio.sleep(wait)
                continue

            # ── 5xx: Server Error ──────────────────────────────
            if resp.status >= 500:
                wait = _backoff_with_jitter(attempt)
                logger.warning(
                    "[HTTP] %d en %s (intento %d/%d). Backoff %.1fs",
                    resp.status, url[:60], attempt + 1, max_retries, wait,
                )
                await resp.release()
                await asyncio.sleep(wait)
                continue

            # ── Éxito (o error 4xx que decide el llamador) ─────
            return resp

        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            if attempt < max_retries - 1:
                wait = _backoff_with_jitter(attempt)
                logger.warning(
                    "[HTTP] Error %s en %s (intento %d/%d). Backoff %.1fs",
                    type(e).__name__, url[:60], attempt + 1, max_retries, wait,
                )
                await asyncio.sleep(wait)
            else:
                logger.error("[HTTP] Error definitivo %s en %s: %s", type(e).__name__, url[:60], e)
                raise

    return None


# ── Session factory ────────────────────────────────────────────────────


async def make_session(
    timeout: int = 30,
    total_retries: int = 3,
) -> aiohttp.ClientSession:
    """Devuelve un ``aiohttp.ClientSession`` con timeout configurado.

    El retry se maneja en ``request_with_retry`` a nivel de cada petición.
    """
    timeout_config = ClientTimeout(total=timeout)
    connector = TCPConnector(limit=20, ttl_dns_cache=300, enable_cleanup_closed=True)
    session = aiohttp.ClientSession(
        timeout=timeout_config,
        connector=connector,
    )
    return session


# ── PageFetcher async ──────────────────────────────────────────────────


class PageFetcher:
    """Pagina una API que devuelve lotes por ``start``/``offset``.

    Versión asíncrona del PageFetcher original. Encapsula el patrón
    común de Crossref/Springer/Elsevier.
    """

    def __init__(
        self,
        *,
        url: str,
        batch_size: int,
        sleep_between: float,
        total_limit: int,
        build_params: Callable[[int], dict],
        extract_items: Callable[[dict], list],
        extract_total: Callable[[dict], int],
        name: str = "API",
        initial_start: int = 0,
        limiter: "RateLimiter | None" = None,
    ) -> None:
        self.url = url
        self.batch_size = batch_size
        self.sleep_between = sleep_between
        self.total_limit = total_limit
        self.build_params = build_params
        self.extract_items = extract_items
        self.extract_total = extract_total
        self.name = name
        self.initial_start = initial_start
        self.limiter = limiter
        #: False si algún lote falló o se omitió en la última ejecución de ``run``.
        self.complete = True

    async def run(
        self,
        session: aiohttp.ClientSession,
        start: int | None = None,
    ) -> list:
        """Ejecuta la paginación de forma asíncrona.

        Tras la ejecución, ``self.complete`` indica si todos los lotes se
        obtuvieron sin errores; los resultados parciales no deben cachearse.
        """
        normalized: list = []
        cur = self.initial_start if start is None else start
        self.complete = True

        first = cur
        while cur - first < self.total_limit and len(normalized) < self.total_limit:
            params = self.build_params(cur)

            try:
                resp = await request_with_retry(
                    session, "GET", self.url, params=params, limiter=self.limiter,
                )
            except Exception as e:
                logger.error("[%s] Falló la petición en start=%d: %s", self.name, cur, e)
                self.complete = False
                cur += self.batch_size
                continue

            if resp is None:
                logger.warning("[%s] Sin respuesta en start=%d. Saltando lote.", self.name, cur)
                self.complete = False
                cur += self.batch_size
                continue

            if resp.status == 429:
                logger.warning(
                    "[%s] 429 persistente en start=%d. Se detiene la paginación.",
                    self.name, cur,
                )
                self.complete = False
                break

            if resp.status != 200:
                logger.warning(
                    "[%s] Error %d en start=%d. Se omite el lote.",
                    self.name, resp.status, cur,
                )
                self.complete = False
                cur += self.batch_size
                continue

            try:
                data = await resp.json()
            except (aiohttp.ContentTypeError, ValueError):
                logger.warning("[%s] Respuesta no JSON en start=%d.", self.name, cur)
                self.complete = False
                cur += self.batch_size
                continue

            items = self.extract_items(data)
            if not items:
                break

            normalized.extend(items)

            total = self.extract_total(data)
            if len(normalized) >= total:
                break

            cur += self.batch_size
            if self.sleep_between:
                await asyncio.sleep(self.sleep_between)

        return normalized[: self.total_limit]
