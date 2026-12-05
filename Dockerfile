# syntax=docker/dockerfile:1.7
# One image for every Python workload (world, pipeline, api, jobs); the command picks the role.

FROM ghcr.io/astral-sh/uv:0.9.26-python3.11-bookworm-slim AS build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Dependencies first: this layer is reused until uv.lock changes.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --frozen --no-dev --no-install-project
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev

FROM python:3.11-slim-bookworm AS runtime
RUN groupadd --system --gid 10001 tower && useradd --system --uid 10001 --gid tower --home /app tower \
    && mkdir -p /data/lake /data/state /data/models && chown -R tower:tower /data
WORKDIR /app
COPY --from=build --chown=tower:tower /app /app
COPY --chown=tower:tower config ./config
COPY --chown=tower:tower models ./models
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    MLFLOW_ENABLE_ARTIFACTS_PROGRESS_BAR=false \
    TOWER_LAKE__ROOT=/data/lake \
    TOWER_STATE_DIR=/data/state
USER tower
EXPOSE 8040
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s \
    CMD python -c "import os,urllib.request; os.environ.get('TOWER_ROLE','api')!='api' or urllib.request.urlopen('http://127.0.0.1:8040/api/health')"
CMD ["tower", "api", "--host", "0.0.0.0", "--port", "8040"]
