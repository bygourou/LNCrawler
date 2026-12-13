# syntax=docker/dockerfile:1
FROM python:3.15-slim

# Install uv from the pinned official image (https://docs.astral.sh/uv/guides/integration/docker/).
COPY --from=ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 /uv /uvx /bin/

# The source directory is bind-mounted at runtime (see docker-compose.yml), so the venv
# must live outside /app/lncrawler-api — otherwise the mount would hide it and the
# host's own .venv would show through. UV_PYTHON_DOWNLOADS=0 makes uv use the image's
# system Python instead of downloading a managed interpreter; UV_PYTHON pins which one
# (3.15, matching requires-python/.python-version), so uv cannot drift to the python3-dev
# interpreter from Debian's /usr/bin/python3.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON=3.15 \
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
ARG PLAYWRIGHT_VERSION=1.66.0
RUN --mount=type=cache,target=/root/.cache/uv \
    uv venv --python 3.15 /opt/venv \
    && uv pip install "playwright==${PLAYWRIGHT_VERSION}" \
    && playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

# Install the Python dependencies from the lockfile (uv's download cache is kept
# between builds). --locked asserts uv.lock is up to date with pyproject.toml.
# --no-install-project: this is an application run from the bind-mounted source tree,
# not a package to install into the venv. These copies exist only for this install
# layer; at runtime the bind-mounted source tree hides them.
# INSTALL_TEST_DEPS=true (dev boxes, API_TEST_DEPS in .env) adds the `test` group:
# what `manage.py test` needs inside the container (tblib lets --parallel report failures).
ARG INSTALL_TEST_DEPS=false
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project \
        $( [ "${INSTALL_TEST_DEPS}" = "true" ] && echo --group test ) \
    && { test "$(python -c 'import importlib.metadata; print(importlib.metadata.version("playwright"))')" = "${PLAYWRIGHT_VERSION}" \
        || { echo "playwright in uv.lock != PLAYWRIGHT_VERSION=${PLAYWRIGHT_VERSION}; update the ARG"; exit 1; }; }

# Copy the startup scripts
COPY start.sh start_crawler.sh start_scheduler.sh /app/lncrawler-api/
RUN sed -i 's/\r$//' /app/lncrawler-api/start.sh /app/lncrawler-api/start_crawler.sh /app/lncrawler-api/start_scheduler.sh \
    && chmod +x /app/lncrawler-api/start.sh /app/lncrawler-api/start_crawler.sh /app/lncrawler-api/start_scheduler.sh

# Create logs directory for gunicorn
RUN mkdir -p /app/lncrawler-api/logs

# Expose the port
EXPOSE 8000

# We don't need to define CMD here as it will be specified in docker-compose.yml
