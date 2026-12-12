# syntax=docker/dockerfile:1
FROM python:3.14-slim

# Install uv from the pinned official image (https://docs.astral.sh/uv/guides/integration/docker/).
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /uvx /bin/

# The source directory is bind-mounted at runtime (see docker-compose.yml), so the venv
# must live outside /app/lncrawler-api — otherwise the mount would hide it and the
# host's own .venv would show through. UV_PYTHON_DOWNLOADS=0 makes uv use the image's
# system Python 3.14 instead of downloading a managed interpreter.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_DEV=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=0 \
    VIRTUAL_ENV=/opt/venv \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PATH="/opt/venv/bin:$PATH"

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    postgresql-client \
    gcc \
    python3-dev \
    libpq-dev \
    p7zip-full \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# Set up the working directory
WORKDIR /app/lncrawler-api

# Install Playwright and its Chromium browser first, in its own layer, so changing
# another dependency does not download the browser again.
# Native (curl_cffi) crawling works without it; the browser is the antibot fallback.
# The venv is created here (outside the bind-mounted source tree) and the later
# `uv sync` reuses it. PLAYWRIGHT_VERSION must match the playwright pinned in
# pyproject.toml/uv.lock — the check after `uv sync` below fails the build otherwise
# (this replaces the old `-c requirements-playwright.txt` constraint, which guaranteed
# the browser matched the installed Playwright version).
ARG PLAYWRIGHT_VERSION=1.63.0
RUN --mount=type=cache,target=/root/.cache/uv \
    uv venv /opt/venv \
    && uv pip install "playwright==${PLAYWRIGHT_VERSION}" \
    && playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

# Install the Python dependencies from the lockfile (uv's download cache is kept
# between builds). --locked asserts uv.lock is up to date with pyproject.toml.
# --no-install-project: this is an application run from the bind-mounted source tree,
# not a package to install into the venv.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project \
    && test "$(python -c 'import importlib.metadata; print(importlib.metadata.version("playwright"))')" = "${PLAYWRIGHT_VERSION}"

# Copy the startup scripts
COPY start.sh start_crawler.sh start_scheduler.sh /app/lncrawler-api/
RUN sed -i 's/\r$//' /app/lncrawler-api/start.sh /app/lncrawler-api/start_crawler.sh /app/lncrawler-api/start_scheduler.sh \
    && chmod +x /app/lncrawler-api/start.sh /app/lncrawler-api/start_crawler.sh /app/lncrawler-api/start_scheduler.sh

# Create logs directory for gunicorn
RUN mkdir -p /app/lncrawler-api/logs

# Expose the port
EXPOSE 8000

# We don't need to define CMD here as it will be specified in docker-compose.yml
