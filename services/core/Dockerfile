# syntax=docker/dockerfile:1
# Repody Core Spine image for both API and Hatchet orchestrator worker
# (role chosen by container command).
#   docker buildx bake -f docker-bake.hcl core --load

FROM python:3.14.10-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS runtime-base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/opt/venv \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    PATH="/opt/venv/bin:$PATH"

# Upgrade Debian security packages and drop base-image pip (vendored msgpack/setuptools).
ARG APT_SECURITY_EPOCH=2026-12-06
RUN : "${APT_SECURITY_EPOCH}" \
    && apt-get update && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && rm -rf /usr/local/lib/python3.14/site-packages/pip \
      /usr/local/lib/python3.14/site-packages/pip-*.dist-info \
      /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.14 \
    && groupadd --system --gid 10001 repody \
    && useradd --system --uid 10001 --gid repody --home-dir /app --shell /usr/sbin/nologin repody \
    && mkdir -p /app \
    && chown repody:repody /app

FROM runtime-base AS build

COPY --from=ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 /uv /uvx /bin/

WORKDIR /src

# Layer 1: third-party wheels from the workspace lockfile. As uv's Docker guide does for a
# workspace (docs.astral.sh/uv/guides/integration/docker), --frozen: the lockfile can't be
# checked without every member's pyproject.toml here; CI checks it with --locked.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --frozen --no-dev --no-install-workspace --no-build --package repody-core

# Layer 2: install the workspace packages as non-editable wheels into /opt/venv.
COPY packages/repody-common/pyproject.toml ./packages/repody-common/pyproject.toml
COPY packages/repody-common/src/ ./packages/repody-common/src/
COPY packages/repody-rules/pyproject.toml ./packages/repody-rules/pyproject.toml
COPY packages/repody-rules/src/ ./packages/repody-rules/src/
COPY services/core/pyproject.toml ./services/core/pyproject.toml
COPY services/core/src/ ./services/core/src/
# Install workspace wheels, keeping only botocore's S3 model (~29 MB saved)
# and supported Babel locale tables (~30 MB saved).
RUN --mount=type=cache,target=/root/.cache/uv \
    uv build --wheel --out-dir /tmp/wheels packages/repody-common \
    && uv build --wheel --out-dir /tmp/wheels packages/repody-rules \
    && uv build --wheel --out-dir /tmp/wheels services/core \
    && uv pip install --python /opt/venv/bin/python --no-deps --no-build /tmp/wheels/*.whl \
    && rm -rf /tmp/wheels \
    && find /opt/venv/lib/python3.14/site-packages/botocore/data -mindepth 1 -maxdepth 1 -type d ! -name s3 -exec rm -rf {} + \
    && find /opt/venv/lib/python3.14/site-packages/babel/locale-data -type f -name '*.dat' \
      ! -name 'root.dat' ! -name 'en*.dat' ! -name 'fr*.dat' ! -name 'de*.dat' \
      ! -name 'es*.dat' ! -name 'it*.dat' ! -name 'nl*.dat' ! -name 'pt*.dat' ! -name 'ar*.dat' \
      -delete

FROM runtime-base AS core

WORKDIR /app

# Root owns the code (read-only to the app); the non-root user only executes it.
COPY --from=build /opt/venv /opt/venv
COPY services/core/alembic.ini ./alembic.ini
COPY services/core/alembic/ ./alembic/
COPY --chmod=755 services/core/scripts/docker-entrypoint.sh ./scripts/docker-entrypoint.sh

# Numeric UID/GID so Kubernetes `runAsNonRoot` can verify non-root statically.
USER 10001:10001

ENV PORT=8000 \
    REPODY_CORE_RUN_MIGRATIONS_ON_STARTUP=false

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; port = os.environ.get('PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/v1/healthz/live', timeout=3)"]

ENTRYPOINT ["/app/scripts/docker-entrypoint.sh"]
CMD ["uvicorn", "repody_core.main:app", "--host", "0.0.0.0", "--port", "8000"]
