FROM python:3.14-slim

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_NO_PROGRESS=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates && rm -rf /var/lib/apt/lists/*

# Install locked runtime deps first so they cache independently of app code.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY apps ./apps

# Run straight from the built venv: `uv run` would re-sync (incl. dev deps) at startup.
ENV PATH="/app/.venv/bin:$PATH"

# Pre-create the artifacts dir so a fresh named volume inherits appuser ownership.
RUN useradd --create-home --shell /usr/sbin/nologin appuser \
    && mkdir -p /app/.artifacts \
    && chown -R appuser:appuser /app
USER appuser

CMD ["python", "-m", "apps.worker.worker", "--poll-jobs", "--interval", "5"]
