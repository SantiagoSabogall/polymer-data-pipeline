FROM python:3.12-slim

# Pinned uv binary, used only to install from uv.lock.
COPY --from=ghcr.io/astral-sh/uv:0.12.5 /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Dependencies first (cached layer), exactly as pinned in uv.lock.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

# Project code. The project is installed in editable mode on purpose: the
# package resolves .cache/ and downloads/ relative to its source tree, so
# they must live under /app (where the volumes are mounted).
COPY src/ ./src/
COPY app.py main.py ./
COPY .streamlit/ ./.streamlit/
RUN uv sync --frozen --no-dev

# Unprivileged runtime user owning only the writable directories.
RUN useradd --create-home --uid 1000 app \
    && mkdir -p .cache downloads \
    && chown app:app .cache downloads
USER app

EXPOSE 8501

HEALTHCHECK --interval=30s --timeout=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8501/_stcore/health')"

CMD ["streamlit", "run", "app.py", "--server.port=8501", "--server.address=0.0.0.0"]
