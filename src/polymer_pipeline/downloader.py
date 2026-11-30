"""Open-access article downloader for the polymer-data-pipeline.

Downloads PDF articles from URLs provided by the fetchers into a local
``downloads/`` folder. Handles rate limiting, error recovery, PDF
validation, and a download manifest for tracking state.

Optionally uploads downloaded PDFs to Cloudflare R2 storage.

Uses aiohttp for async HTTP consistent with the rest of the pipeline.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import ipaddress
import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlparse

import aiohttp

from polymer_pipeline.http import MAX_RETRY_AFTER, _parse_retry_after
from polymer_pipeline.r2_storage import R2Storage

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DOWNLOAD_DIR = PROJECT_ROOT / "downloads"
MANIFEST_PATH = DOWNLOAD_DIR / "manifest.json"
PDF_MAGIC = b"%PDF"
MAX_FILENAME_LENGTH = 120
CHUNK_SIZE = 8192
MAX_FILE_SIZE = 50 * 1024 * 1024
MAX_REDIRECTS = 5
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_ALLOWED_SCHEMES = {"http", "https"}

DEFAULT_RATE_LIMIT = 0.5
RATE_LIMITS: dict[str, float] = {
    "api.openalex.org": 0.15,
    "api.semanticscholar.org": 1.0,
    "api.lens.org": 0.15,
    "api.crossref.org": 0.1,
    "doi.org": 0.1,
    "www.ncbi.nlm.nih.gov": 0.35,
}


@dataclass
class DownloadResult:
    doi: str
    title: str
    pdf_url: str
    filename: str = ""
    success: bool = False
    error: str = ""
    file_size: int = 0
    sha256: str = ""


@dataclass
class _Fetched:
    """Resultado de un GET (tras seguir redirecciones validadas)."""
    url: str
    status: int = 0
    headers: dict = field(default_factory=dict)
    body: bytes = b""
    error: str = ""


async def _is_public_host(host: str | None) -> bool:
    """True si ``host`` solo resuelve a direcciones IP públicas (globales).

    Evita SSRF hacia localhost, redes privadas o metadatos de la nube
    (169.254.169.254) cuando la app corre en un servidor.
    """
    if not host:
        return False
    try:
        addresses = [ipaddress.ip_address(host.strip("[]"))]
    except ValueError:
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(host, None)
        except OSError:
            return False
        addresses = [ipaddress.ip_address(info[4][0].split("%")[0]) for info in infos]
    return bool(addresses) and all(addr.is_global for addr in addresses)


async def _validate_url(url: str) -> str:
    """Devuelve un mensaje de error si ``url`` no se puede descargar, o ``""``."""
    parsed = urlparse(url)
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        return f"URL scheme not allowed: {parsed.scheme or '(none)'}"
    if not await _is_public_host(parsed.hostname):
        return f"Host not allowed (private or unresolvable): {parsed.hostname}"
    return ""


class DownloadRateLimiter:
    def __init__(self, rate_limits: dict[str, float] | None = None,
                 default: float = DEFAULT_RATE_LIMIT):
        self._limits = rate_limits or RATE_LIMITS
        self._default = default
        self._last_request: dict[str, float] = {}
        self._lock = asyncio.Lock()

    async def wait_if_needed(self, url: str) -> None:
        domain = urlparse(url).netloc
        min_interval = self._limits.get(domain, self._default)
        async with self._lock:
            now = time.monotonic()
            last = self._last_request.get(domain, 0.0)
            elapsed = now - last
            if elapsed < min_interval:
                await asyncio.sleep(min_interval - elapsed)
            self._last_request[domain] = time.monotonic()


def is_valid_pdf(data: bytes) -> bool:
    return len(data) >= 4 and data[:4] == PDF_MAGIC


def doi_to_filename(doi: str) -> str:
    safe = doi.replace("/", "_").replace(":", "_")
    safe = re.sub(r"[^a-zA-Z0-9._-]", "_", safe)
    return f"{safe}.pdf"


def title_to_filename(title: str) -> str:
    text = title.lower().strip()
    text = re.sub(r"[^a-z0-9]+", "_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    return f"_no_doi_{text[:MAX_FILENAME_LENGTH]}.pdf"


class ArticleDownloader:
    def __init__(
        self,
        download_dir: Path | str = DOWNLOAD_DIR,
        rate_limiter: DownloadRateLimiter | None = None,
        max_concurrent: int = 3,
        r2_storage: R2Storage | None = None,
    ):
        self.download_dir = Path(download_dir)
        self.download_dir.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.download_dir / MANIFEST_PATH.name
        self.rate_limiter = rate_limiter or DownloadRateLimiter()
        self.max_concurrent = max_concurrent
        self.r2_storage = r2_storage
        self._manifest = self._load_manifest()

    def _load_manifest(self) -> dict:
        if self.manifest_path.exists():
            try:
                return json.loads(self.manifest_path.read_text("utf-8"))
            except (json.JSONDecodeError, OSError):
                return {}
        return {}

    def _save_manifest(self) -> None:
        self.manifest_path.write_text(
            json.dumps(self._manifest, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def _resolve_filename(self, doi: str, title: str) -> str:
        if doi:
            return doi_to_filename(doi)
        return title_to_filename(title)

    def _make_unique(self, filename: str) -> str:
        path = self.download_dir / filename
        if not path.exists():
            return filename
        stem = Path(filename).stem
        suffix = Path(filename).suffix
        counter = 1
        while path.exists():
            filename = f"{stem}_{counter}{suffix}"
            path = self.download_dir / filename
            counter += 1
        return filename

    async def download_pdf(
        self,
        session: aiohttp.ClientSession,
        url: str,
        doi: str = "",
        title: str = "",
        max_retries: int = 2,
        upload_to_r2: bool = False,
        _depth: int = 0,
    ) -> DownloadResult:
        result = DownloadResult(doi=doi, title=title, pdf_url=url)

        if not url:
            result.error = "No URL provided"
            return result

        filename = self._resolve_filename(doi, title)
        filepath = self.download_dir / filename

        if filename in self._manifest and filepath.exists():
            entry = self._manifest[filename]
            result.filename = filename
            result.success = True
            result.file_size = entry.get("file_size", 0)
            result.sha256 = entry.get("sha256", "")

            if upload_to_r2 and self.r2_storage:
                if entry.get("uploaded_to_r2"):
                    result.error = "Already exists in R2"
                elif not self.r2_storage.file_exists(filename):
                    uploaded = self.r2_storage.upload_file(filepath, filename)
                    if uploaded:
                        self._manifest[filename]["uploaded_to_r2"] = True
                        self._save_manifest()
                        result.error = "uploaded to R2"
                    else:
                        result.error = "Downloaded but R2 upload failed"
                else:
                    self._manifest[filename]["uploaded_to_r2"] = True
                    self._save_manifest()
                    result.error = "Already exists in R2"
            else:
                result.error = "Already downloaded (cached)"

            return result

        last_error = ""
        timeout = aiohttp.ClientTimeout(total=60, connect=10)
        for attempt in range(max_retries + 1):
            try:
                fetched = await self._fetch(session, url, timeout)

                # Errores de política (esquema/host no permitido, tamaño
                # excedido, demasiadas redirecciones): no se reintentan.
                if fetched.error:
                    last_error = fetched.error
                    break

                status = fetched.status
                if status == 429:
                    last_error = "429 Too Many Requests"
                    wait = _parse_retry_after(fetched.headers.get("Retry-After"))
                    wait = 5.0 if wait is None else wait
                    if attempt < max_retries and wait <= MAX_RETRY_AFTER:
                        await asyncio.sleep(wait)
                        continue
                    break

                if status in (403, 404):
                    last_error = f"HTTP {status}"
                    break

                if status >= 500:
                    last_error = f"HTTP {status}"
                    if attempt < max_retries:
                        await asyncio.sleep(2 ** (attempt + 1))
                        continue
                    break

                if status != 200:
                    last_error = f"HTTP {status}"
                    break

                buffer = fetched.body
                total_size = len(buffer)
                if total_size == 0:
                    last_error = "Empty response body"
                    break

                if not is_valid_pdf(buffer):
                    if _depth < 3 and b"<html" in buffer[:2048].lower():
                        extracted = self._extract_pdf_link_from_html(buffer, fetched.url)
                        if extracted and extracted != url:
                            return await self.download_pdf(
                                session, extracted, doi, title,
                                max_retries=max_retries - attempt,
                                upload_to_r2=upload_to_r2,
                                _depth=_depth + 1,
                            )
                    last_error = "Not a valid PDF"
                    break

                filename = self._make_unique(filename)
                filepath = self.download_dir / filename
                filepath.write_bytes(buffer)

                sha256 = hashlib.sha256(buffer).hexdigest()
                result.filename = filename
                result.success = True
                result.file_size = total_size
                result.sha256 = sha256

                self._manifest[filename] = {
                    "doi": doi, "title": title, "pdf_url": url,
                    "filename": filename, "file_size": total_size,
                    "sha256": sha256,
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "uploaded_to_r2": False,
                }
                self._save_manifest()

                if upload_to_r2 and self.r2_storage:
                    r2_key = filename
                    if not self.r2_storage.file_exists(r2_key):
                        uploaded = self.r2_storage.upload_file(filepath, r2_key)
                        if uploaded:
                            self._manifest[filename]["uploaded_to_r2"] = True
                            self._save_manifest()
                            result.error = "Downloaded + uploaded to R2"
                        else:
                            result.error = "Downloaded but R2 upload failed"
                    else:
                        self._manifest[filename]["uploaded_to_r2"] = True
                        self._save_manifest()
                        result.error = "Already exists in R2"

                return result

            except asyncio.TimeoutError:
                last_error = "Request timed out"
                if attempt < max_retries:
                    await asyncio.sleep(2 ** attempt)
                    continue
                break
            except aiohttp.ClientError as e:
                last_error = f"Connection error: {e}"
                if attempt < max_retries:
                    await asyncio.sleep(2 ** attempt)
                    continue
                break
            except Exception as e:
                last_error = f"Request error: {e}"
                break

        result.error = last_error
        return result

    async def _fetch(
        self,
        session: aiohttp.ClientSession,
        url: str,
        timeout: aiohttp.ClientTimeout,
    ) -> _Fetched:
        """GET con redirecciones manuales: cada salto se valida antes de seguirlo.

        Lee el cuerpo solo si el estado es 200 y corta (con error) al superar
        ``MAX_FILE_SIZE``, de modo que un archivo truncado nunca se guarda.
        """
        current = url
        for _hop in range(MAX_REDIRECTS + 1):
            error = await _validate_url(current)
            if error:
                return _Fetched(url=current, error=error)
            await self.rate_limiter.wait_if_needed(current)
            async with session.get(current, timeout=timeout, allow_redirects=False) as resp:
                location = resp.headers.get("Location")
                if resp.status in _REDIRECT_STATUSES and location:
                    current = urljoin(current, location)
                    continue
                if resp.status != 200:
                    return _Fetched(url=current, status=resp.status, headers=dict(resp.headers))
                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.content.iter_chunked(CHUNK_SIZE):
                    total += len(chunk)
                    if total > MAX_FILE_SIZE:
                        return _Fetched(
                            url=current, status=200,
                            error=f"File exceeds {MAX_FILE_SIZE} bytes",
                        )
                    chunks.append(chunk)
                return _Fetched(url=current, status=200, body=b"".join(chunks))
        return _Fetched(url=current, error="Too many redirects")

    @staticmethod
    def _extract_pdf_link_from_html(html_bytes: bytes, base_url: str = "") -> str | None:
        """Busca un enlace a PDF en una página HTML y lo resuelve contra ``base_url``."""
        text = html_bytes.decode("utf-8", errors="ignore")
        patterns = [
            r'href="([^"]*\.pdf[^"]*)"',
            r'href=\'([^\']*\.pdf[^\']*)\'',
        ]
        for pat in patterns:
            match = re.search(pat, text, re.IGNORECASE)
            if match:
                href = html.unescape(match.group(1).strip())
                return urljoin(base_url, href) if base_url else href
        return None

    async def download_batch(
        self,
        articles: list[dict],
        upload_to_r2: bool = False,
        progress_callback: Callable[[int, int, str, str], None] | None = None,
    ) -> list[DownloadResult]:
        results: list[DownloadResult] = []
        downloadable = [art for art in articles if art.get("pdf_url")]
        total = len(downloadable)

        if total == 0:
            logger.info("[Downloader] No hay artículos con URLs de PDF para descargar.")
            return results

        r2_msg = " + upload a R2" if upload_to_r2 and self.r2_storage else ""
        logger.info("[Downloader] Iniciando descarga de %d PDFs%s...", total, r2_msg)
        success_count = 0
        fail_count = 0
        semaphore = asyncio.Semaphore(self.max_concurrent)

        async def _download_one(
            session: aiohttp.ClientSession,
            art: dict,
        ) -> DownloadResult:
            async with semaphore:
                return await self.download_pdf(
                    session,
                    url=art["pdf_url"],
                    doi=art.get("doi", ""),
                    title=art.get("title", ""),
                    upload_to_r2=upload_to_r2,
                )

        headers = {
            "User-Agent": "polymer-pipeline/1.0 (PDF-downloader)",
            "Accept": "application/pdf, */*;q=0.1",
        }

        connector = aiohttp.TCPConnector(limit=self.max_concurrent)
        async with aiohttp.ClientSession(headers=headers, connector=connector) as session:
            tasks = [_download_one(session, art) for art in downloadable]
            for coro in asyncio.as_completed(tasks):
                result = await coro
                results.append(result)
                if result.success:
                    success_count += 1
                else:
                    fail_count += 1
                done = success_count + fail_count

                if progress_callback:
                    if "uploaded to R2" in result.error:
                        status = "uploaded"
                    elif "Already exists in R2" in result.error:
                        status = "skipped"
                    elif result.success:
                        status = "ok"
                    else:
                        status = "failed"
                    progress_callback(done, total, result.filename, status)

                if done % 50 == 0 or done == total:
                    logger.info(
                        "  [Downloader] %d/%d (%d OK, %d fallidos)",
                        done, total, success_count, fail_count,
                    )

        logger.info(
            "[Downloader] Completo: %d descargados, %d fallidos",
            success_count, fail_count,
        )

        if upload_to_r2 and self.r2_storage:
            self.r2_storage.upload_manifest(self.manifest_path)
            logger.info("[Downloader] Manifest sincronizado a R2")

        return results
