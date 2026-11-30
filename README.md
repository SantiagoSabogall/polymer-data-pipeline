# Polymer Data Pipeline

Scientific literature aggregation system for polymer and packaging research. It queries 8 academic databases concurrently, normalizes and deduplicates the results, and provides an interactive Streamlit dashboard for exploring and exporting them.

## Overview

The tool automates the search phase of a systematic review in polymer science. One query is translated into the syntax of each API, all selected sources are queried at the same time, the results are normalized to a common schema, filtered for relevance and deduplicated. The web interface then lets you filter, chart, export and download PDFs.

There are three search modes:
- **Presets (L1-L4)**: pre-configured searches for four research levels (blends, additives, packaging, biodegradable polymers).
- **Free search**: your own boolean query.
- **Visual builder**: build the query from groups of terms without writing boolean syntax.

## Features

- **Concurrent fetching**: every (level × query × source) task runs concurrently with `asyncio` and `aiohttp`. A failing source returns an error for its task and the others continue.
- **Per-request rate limiting**: every HTTP request and every retry waits for a slot in that API's limiter (Crossref 40/s, PubMed 9/s, and so on).
- **Retries with a cap**: 5xx and 429 responses are retried with exponential backoff and jitter. `Retry-After` waits are capped at 60 s; if an API asks for longer, that source stops for the query instead of hanging the run.
- **Cache**: API responses are cached for 1 hour, keyed by every parameter that changes the result. Partial results are never cached.
- **Boolean query parser**: understands parentheses, `AND`, `OR` and quoted phrases, including `OR` between groups.
- **Relevance filtering and deduplication** by DOI and normalized title.
- **Interactive charts** (Plotly): by year, journal, keyword, source and level.
- **Data quality metrics**: coverage of DOI, abstract and PDF link.
- **Multi-row selection**: export only the articles you select.
- **Export**: CSV, BibTeX and JSON, with escaping for LaTeX and protection against spreadsheet formula injection.
- **Saved searches**: store and reload search configurations.
- **PDF download**: save PDFs on the server or upload them to Cloudflare R2.
- **Docker**: one-command deployment with locked dependency versions and a non-root user.

## Supported Databases

| Database | Rate limit | API key | Query syntax | Relevance filter applied by the app |
|----------|-----------|---------|--------------|-------------------------------------|
| Crossref | 40 req/s | None (email recommended) | Wildcards (`term*`) | Yes |
| PubMed | 9 req/s | Optional (`PUBMED_API_KEY`) | `term[Title/Abstract]` | Yes |
| Springer | 8 req/s | **Required** | Plain boolean | No, trusts the API's relevance |
| Elsevier (Scopus) | 5 req/s | **Required** | `TITLE-ABS-KEY(term)` | No, trusts the API's relevance |
| OpenAlex | 9 req/s (shared with MDPI) | Optional | Plain boolean | No, trusts the API's relevance |
| MDPI | shared with OpenAlex | Optional (OpenAlex key) | Plain boolean, via the OpenAlex publisher filter | No, trusts the API's relevance |
| Semantic Scholar | 8 req/s | Optional | `+` for AND, `\|` for OR | Yes (presets only) |
| Lens | 8 req/s | **Required** | Plain boolean | Yes |

Springer, Elsevier and Lens return no results without their key. The pipeline still runs and those sources simply contribute nothing. OpenAlex and MDPI use the same API, so they share one rate limiter.

## Installation

Requires Python 3.10 or higher.

```bash
git clone https://github.com/SantiagoSabogall/polymer-data-pipeline.git
cd polymer-data-pipeline

# Install with uv (recommended, uses the exact versions in uv.lock)
uv sync

# Or with pip
pip install .
```

## Configuration

Copy the example environment file and fill in your keys:

```bash
cp .env.example API_KEY.env
```

`API_KEY.env` is listed in `.gitignore` and `.dockerignore`, so it is never committed or copied into the Docker image.

```
# Recommended for the Crossref polite pool (sent as User-Agent)
CROSSREF_POLITE_EMAIL=your.email@university.edu

# PubMed (a key raises the limit from 3/s to 9/s)
NCBI_EMAIL=your.email@university.edu
PUBMED_API_KEY=your_ncbi_key

# Required for these sources to return results
SPRINGER_META_API_KEY=your_springer_key
ELSEVIER_API_KEY=your_elsevier_key
LENS_API_KEY=your_lens_key

# Optional
OPENALEX_EMAIL=your.email@university.edu
OPENALEX_API_KEY=
SEMANTIC_SCHOLAR_API_KEY=your_s2_key

# Optional — Cloudflare R2 for PDF storage
R2_ACCESS_KEY=your_r2_access_key
R2_SECRET_KEY=your_r2_secret_key
R2_ENDPOINT=https://your_account_id.r2.cloudflarestorage.com
R2_BUCKET_NAME=polymer-papers
# Enables "Eliminar todos los PDFs de R2". Leave empty to hide it.
R2_ADMIN_PASSWORD=
```

If `OPENALEX_EMAIL` is empty, no email is sent to OpenAlex. R2 is optional; without it the PDF features save to local disk only.

## Usage

### Web interface (recommended)

```bash
uv run streamlit run app.py
```

Opens the dashboard at `http://localhost:8501`. The interface is in Spanish. From it you can:
- Choose the search mode, the sources and the number of results per query (50 to 1000, default 250).
- Run the pipeline with the **Ejecutar Pipeline** button or `Ctrl+Enter`. **Nueva búsqueda** (or `Esc`) clears the results.
- Save the current search under a name and load it later.
- Filter the results by text, year range, source and level. The year range starts at the oldest and ends at the newest year in your results. **Incluir artículos sin año** (on by default) keeps articles without a year.
- See summary metrics and data quality coverage.
- Select rows in the results table and export only those, or export everything.
- Browse the charts in five tabs: Por Año, Revistas, Keywords, Fuentes, Niveles.
- Download PDFs to the server's `downloads/` folder or upload them to R2.

### Command line

```bash
uv run python main.py
```

Runs all preset levels against all sources and writes, in the project root:
- `consolidated_results.json`: normalized article data
- `consolidated_results.csv`: spreadsheet format
- `consolidated_results.bib`: BibTeX for LaTeX
- `dashboard.html`: static HTML dashboard
- `plots_output/`: static Matplotlib charts

## Search Modes

### Presets (L1-L4)

Pre-configured searches. Select one or more levels:

| Level | Topic | Filter groups (an article must match at least 2) |
|-------|-------|--------------------------------------------------|
| L1 | Polyester blends | polyester terms · blend/copolymer terms · barrier terms |
| L2 | Polyester with additives | polyester terms · additive/filler/nanoparticle terms · barrier terms |
| L3 | Packaging | packaging/film terms · barrier terms · polyester terms |
| L4 | Biodegradable | PBAT/PLA/PHB/biopolymer terms · barrier terms · packaging/film terms |

The preset filter checks the **title only**, and only for Crossref, PubMed, Semantic Scholar and Lens. Springer, Elsevier, OpenAlex and MDPI results are kept as the API returns them. The term lists live in `src/polymer_pipeline/dict.py`.

### Free search

Write a boolean query with `AND`, `OR`, parentheses and quoted phrases:

```
(polyester OR PET) AND (barrier OR permeability)
```

| Query | What it finds |
|-------|--------------|
| `(polyester OR PET) AND (barrier OR permeability)` | Polyester articles about barrier properties |
| `(PLA OR PHB) AND (food packaging)` | Biopolymers for food packaging |
| `("high oxygen barrier") AND (polyester OR PET)` | Exact phrase plus material |
| `(nanoclay OR graphene) AND (polyester) AND (barrier)` | Nanocomposites with barrier |
| `(PLA OR PHB) OR (PBAT OR PBS)` | Any of the four biopolymers |

Nested queries such as `((a OR b) AND c) OR d` are converted to an equivalent AND of OR groups before being sent to each API. A malformed query (for example an unclosed parenthesis or quote) is sent to the APIs as typed, without translation.

**Optional filter:** enter comma-separated terms to keep only articles whose title + abstract contains at least one of them. If you leave the field empty, no relevance filter is applied and you get everything the APIs return. Semantic Scholar results are not filtered in this mode.

### Visual builder

Build the query from groups of terms:

1. **Create groups**: each group is one concept (material, property, application). **Agregar grupo** adds an empty group.
2. **Add terms**: write synonyms inside each group, one per line. Groups without terms are ignored.
3. **Choose the operator**: `AND` (all groups must match) or `OR` (any group matches).
4. **Preview**: the generated boolean query is shown in real time.

Example:

| Group | Terms |
|-------|-------|
| Material | polyester, PET |
| Nanomaterial | nanoclay, graphene, silica |
| Property | barrier, permeability |

With `AND` the generated query is:

```
(polyester OR PET) AND (nanoclay OR graphene OR silica) AND (barrier OR permeability)
```

**Aplicar filtro de relevancia** (on by default) checks title + abstract:
- With `AND`, an article must match at least 2 groups (or 1 if there is only one group).
- With `OR`, matching any term is enough.

Unchecking it turns the filter off completely.

### How queries translate to each API

| Term | Crossref | PubMed | Elsevier | Semantic Scholar |
|------|----------|--------|----------|------------------|
| `polyester` | `polyester*` | `polyester[Title/Abstract]` | `TITLE-ABS-KEY(polyester)` | `polyester` |
| `"high barrier"` | `"high barrier"` | `"high barrier"[Title/Abstract]` | `TITLE-ABS-KEY("high barrier")` | `"high barrier"` |
| `A OR B` | `A* OR B*` | `A[Title/Abstract] OR B[Title/Abstract]` | `TITLE-ABS-KEY(A) OR TITLE-ABS-KEY(B)` | `A \| B` |
| `(…) AND (…)` | `AND` | `AND` | `AND` | `+` |

Springer, OpenAlex, MDPI and Lens receive the plain boolean query, with multi-word terms in quotes. The translation is in `src/polymer_pipeline/query_builder.py`.

Known limitation: "PET" also means *positron emission tomography* in PubMed, and `PET*` in Crossref matches words like "petroleum". Prefer "polyethylene terephthalate" when that noise matters.

## How the Pipeline Works

1. **Task building** (`core.py`): one task per (level × query × source).
2. **Fetching** (`fetchers/`): each fetcher checks the cache, translates the query, pages through the API up to the requested maximum and normalizes each record.
3. **Filtering** (`filters.py`): applies the relevance rules described above.
4. **Deduplication** (`core.py`): an article is a duplicate if it shares a DOI, or a normalized title (lowercase, no punctuation, collapsed spaces) with an article already kept. When the same article arrives with and without a DOI, the copy with the DOI is kept. Two articles with different DOIs are both kept even if their titles match (for example two "Editorial" entries). The first level that finds an article keeps it.

### Normalized schema

```json
{
  "title": "Article title",
  "author": "First author",
  "journal": "Journal name",
  "year": "2024",
  "doi": "10.xxxx/xxxxx",
  "source": "Crossref",
  "abstract": "Full abstract text",
  "pdf_url": "https://...",
  "level": "L1"
}
```

DOIs are lowercased and stripped of the `https://doi.org/` prefix. When a source has no year, `year` is an empty string. PubMed titles and abstracts keep text inside inline markup such as italics and subscripts.

### Network behaviour

- **Rate limiting** (`rate_limiter.py`): a sliding-window limiter per API. Each run gets its own lock per event loop, so repeated runs in Streamlit don't fail with "bound to a different event loop", and the lock is released while a request waits for its slot.
- **Retries** (`http.py`): up to 5 attempts with exponential backoff and jitter on 5xx and 429. A `Retry-After` (seconds or HTTP date) above 60 s is not waited; the 429 is returned and the source stops for that query. Lens applies the same cap to its `x-rate-limit-retry-after-seconds` header.
- **Cache** (`cache.py`): JSON files in `.cache/` with a 1-hour TTL, written atomically. The key includes the source, the query and every fetch parameter (max results, filter mode, quote handling). Results from a fetch where any page failed are not cached, so the next run tries again.

## Export

| Format | Content |
|--------|---------|
| CSV | `level, title, author, journal, year, doi, source, pdf_url`. Cells starting with `=`, `+`, `-` or `@` get a leading apostrophe so spreadsheets don't run them as formulas. The abstract is not included. |
| BibTeX | One `@article` per result. `\ & % $ # _ { } ~ ^` are escaped for LaTeX. Keys look like `Cro_2024_1`, or `Cro_nodate_1` without a year. Keys depend on the article's position, so they can change between exports. |
| JSON | The full normalized records, abstract included. |

## PDF Download

The downloader (`downloader.py`) runs up to 3 downloads at a time with a 0.5 s delay per domain. For each article it:
- Tries the PDF link. If the response is an HTML landing page, it looks for a PDF link on that page, resolving relative links.
- Follows at most 5 redirects, and only to public `http(s)` hosts. Loopback, private, link-local and similar addresses are rejected.
- Rejects files over 50 MB and responses that don't start with `%PDF`.
- Records each file with its SHA-256 in `manifest.json` inside the download folder (`downloads/` by default).
- Optionally uploads the file to R2.

"Descargar a disco" saves PDFs on the machine running the app, not on the visitor's computer.

## Cloudflare R2

1. Create a bucket named `polymer-papers` (or set `R2_BUCKET_NAME`).
2. Generate R2 API credentials in the Cloudflare dashboard.
3. Add `R2_ACCESS_KEY`, `R2_SECRET_KEY`, `R2_ENDPOINT` and `R2_BUCKET_NAME` to `API_KEY.env`.
4. Use the "Upload to R2" button in the app.

The app shows how many PDFs the bucket holds. That count is cached for 5 minutes and refreshed after every upload or delete made from the app.

**Deleting everything:** the "Eliminar todos los PDFs de R2" action only appears when `R2_ADMIN_PASSWORD` is set, and asks for that password before deleting. Leave it empty on public deployments.

## Deployment

### Streamlit Cloud

1. Push the repository to GitHub.
2. Go to [share.streamlit.io](https://share.streamlit.io) and connect the repository.
3. Set the main file path to `app.py`.
4. Add your keys under "Secrets". Secrets use TOML, so each value needs quotes:
   ```toml
   CROSSREF_POLITE_EMAIL = "your.email@university.edu"
   SPRINGER_META_API_KEY = "your_springer_key"
   ```
   Top-level secrets are exposed as environment variables, which is where the app reads them.

On a public deployment, anyone with the URL can run searches and trigger downloads. Keep `R2_ADMIN_PASSWORD` empty unless you need the delete action.

### Docker

```bash
docker compose up --build
```

The app is served at `http://localhost:8501`.

- The image installs the exact versions in `uv.lock` (`uv sync --frozen`) and runs as the unprivileged user `app` (uid 1000).
- `API_KEY.env` is never copied into the image. Compose passes it at runtime through `env_file`, so after changing keys `docker compose up -d` is enough, without a rebuild.
- The API cache and downloaded PDFs live in the named volumes `api_cache` and `pdf_downloads`. They survive `docker compose down` and rebuilds; `docker compose down -v` deletes them.
- Saved searches are stored in the container user's home (`~/.polymer-pipeline/searches.json`), which is not a volume, so they are lost when the container is recreated.

To copy the PDFs to your machine:

```bash
docker compose cp app:/app/downloads ./downloads
```

## Project Structure

```
polymer-data-pipeline/
├── app.py                          # Streamlit web interface
├── main.py                         # CLI entry point
├── API_KEY.env                     # Your keys (not tracked)
├── .env.example                    # Key template
├── Dockerfile                      # Image: uv sync --frozen, non-root user
├── docker-compose.yml              # Service, env_file and volumes
├── .dockerignore                   # Build exclusions (secrets, caches)
├── .streamlit/config.toml          # Streamlit theme
├── uv.lock                         # Locked dependency versions
├── src/polymer_pipeline/
│   ├── core.py                     # Pipeline orchestration, dedupe, filters, metrics
│   ├── pipeline.py                 # CLI pipeline (exports, plots, HTML dashboard)
│   ├── http.py                     # Sessions, retry/backoff, paging helper
│   ├── rate_limiter.py             # Per-API limiters
│   ├── cache.py                    # JSON file cache with TTL
│   ├── filters.py                  # Relevance filtering
│   ├── dict.py                     # Preset terms, boolean query and filter rule builders
│   ├── query_builder.py            # Boolean parser and per-API translation
│   ├── sources.py                  # Source registry (colors, built-in relevance)
│   ├── settings.py                 # Configuration and key access
│   ├── models.py                   # TypedDict definitions
│   ├── downloader.py               # PDF downloader (validation, SSRF guard, R2 upload)
│   ├── r2_storage.py               # Cloudflare R2 client
│   ├── r2_manage.py                # R2 status and password-protected delete
│   ├── export.py                   # CSV, BibTeX and JSON export
│   ├── plots_interactive.py        # Plotly charts for the app
│   ├── plots.py                    # Matplotlib charts for the CLI
│   ├── _plot_common.py             # Shared plot helpers
│   ├── dashboard.py                # Static HTML dashboard generator
│   ├── _dashboard_assets.py        # Dashboard HTML/CSS/JS
│   └── fetchers/
│       ├── __init__.py             # Fetcher registry
│       ├── openalex_base.py        # Shared OpenAlex/MDPI logic
│       ├── crossref.py
│       ├── springer.py
│       ├── elsevier.py
│       ├── pubmed.py
│       ├── openalex.py
│       ├── mdpi.py
│       ├── semantic_scholar.py
│       └── lens.py
└── tests/
```

The static dashboard escapes the embedded data and only renders `http(s)` PDF links, so a hostile title or URL in the results cannot run scripts.

## Testing

```bash
# All tests
uv run python -m unittest discover -s tests -v

# One file
uv run python -m unittest tests.test_core -v
```

The suite has 169 tests and needs no network or API keys:

| File | Covers |
|------|--------|
| `test_core.py` | Orchestration, filter modes, deduplication, pagination limits, metrics |
| `test_query_builder.py` | Boolean parsing (parentheses, OR between groups) and per-API translation |
| `test_cache.py` | Cache keys and skipping partial results |
| `test_http.py` | Retry-After cap and 429 handling |
| `test_rate_limiter.py` | Per-request limiting and reuse across event loops |
| `test_lens.py` | Lens 429 wait cap |
| `test_pubmed.py` | Text inside inline markup |
| `test_normalization.py` | Crossref missing dates, OpenAlex email default |
| `test_export.py` | BibTeX escaping and keys, CSV formula protection |
| `test_dashboard.py` | Escaping in the static dashboard |
| `test_downloader.py` | PDF validation, size limit, redirects, private hosts, landing pages, manifest |
| `test_r2_storage.py` | R2 client operations and errors |
| `test_r2_manage.py` | Password-protected delete |
| `test_app.py` | Streamlit UI state (builder groups, saved searches, messages, year filter) |

Most fetchers have no tests for their record normalization against recorded API responses.

## License

MIT
