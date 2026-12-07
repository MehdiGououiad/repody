# syntax=docker/dockerfile:1
# Repody Fraud Shield stateless Hatchet worker image (pool=fraud).
#
#   docker buildx bake -f docker-bake.hcl fraud --load

FROM python:3.14.10-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS runtime-base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/opt/venv \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    MALLOC_ARENA_MAX=2 \
    PATH="/opt/venv/bin:$PATH"

# Upgrade Debian security packages, install jemalloc (it returns parsing memory to the OS where
# glibc arenas keep it), then drop base-image pip (vendored msgpack/setuptools). pypdfium2 and
# Pillow ship their own native libraries.
ARG APT_SECURITY_EPOCH=2026-12-06
RUN : "${APT_SECURITY_EPOCH}" \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      libjemalloc2 \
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
    uv sync --frozen --no-dev --no-install-workspace --no-build --package repody-fraud

# Layer 2: install repody-common and repody-fraud as non-editable wheels into /opt/venv.
COPY packages/repody-common/pyproject.toml ./packages/repody-common/pyproject.toml
COPY packages/repody-common/src/ ./packages/repody-common/src/
COPY services/fraud/pyproject.toml ./services/fraud/pyproject.toml
COPY services/fraud/src/ ./services/fraud/src/
# Install workspace wheels and keep only botocore's S3 model (~29 MB saved).
RUN --mount=type=cache,target=/root/.cache/uv \
    uv build --wheel --out-dir /tmp/wheels packages/repody-common \
    && uv build --wheel --out-dir /tmp/wheels services/fraud \
    && uv pip install --python /opt/venv/bin/python --no-deps --no-build /tmp/wheels/*.whl \
    && rm -rf /tmp/wheels \
    && find /opt/venv/lib/python3.14/site-packages/botocore/data -mindepth 1 -maxdepth 1 -type d ! -name s3 -exec rm -rf {} +

FROM runtime-base AS fraud

WORKDIR /app

# Root owns the code (read-only to the app); the non-root user only executes it.
COPY --from=build /opt/venv /opt/venv
COPY --chmod=755 services/fraud/scripts/docker-entrypoint.sh ./scripts/docker-entrypoint.sh

ENV HATCHET_CLIENT_WORKER_HEALTHCHECK_ENABLED=true

HEALTHCHECK --interval=15s --timeout=5s --start-period=25s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/health', timeout=3)"]

ENTRYPOINT ["/app/scripts/docker-entrypoint.sh"]
CMD ["python", "-m", "repody_fraud.worker"]

# Numeric UID/GID so Kubernetes `runAsNonRoot` can verify non-root statically.
USER 10001:10001
