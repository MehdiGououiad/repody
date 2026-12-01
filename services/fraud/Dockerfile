# syntax=docker/dockerfile:1
# Repody Fraud Shield image for API + CPU/GPU Hatchet workers (role chosen by container command).
# Targets:
#   fraud      - CPU production target (Tier 1 PDF/sig/C2PA + Tier 2 math/IBAN/MRZ + ImageHash/pgvector + OpenCV/Pillow)
#   fraud-gpu  - Optional GPU/air-gap target extending `fraud` with FRAUD_EXTRAS and /app/models weights dir
#
#   docker buildx bake -f docker-bake.hcl fraud --load
#   docker buildx bake -f docker-bake.hcl fraud-gpu --load

FROM python:3.14.10-slim@sha256:22eafb370920ad8b429e0aec3fff433e0669968519f5d60469d83729c138b28b AS runtime-base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/opt/venv \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    MALLOC_ARENA_MAX=2 \
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 \
    MKL_NUM_THREADS=1 \
    OPENCV_NUM_THREADS=1 \
    NUMEXPR_NUM_THREADS=1 \
    PATH="/opt/venv/bin:$PATH"

# Upgrade Debian security packages, install minimal shared libs required by opencv-python-headless,
# onnxruntime, pypdfium2, and Pillow, plus jemalloc to prevent glibc arena RSS retention,
# then drop base-image pip (vendored msgpack/setuptools).
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      libglib2.0-0 \
      libgomp1 \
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

# Layer 1: resolve and install third-party wheels from the root uv workspace lockfile.
COPY pyproject.toml uv.lock ./
COPY packages/repody-common/pyproject.toml ./packages/repody-common/pyproject.toml
COPY services/core/pyproject.toml ./services/core/pyproject.toml
COPY services/fraud/pyproject.toml ./services/fraud/pyproject.toml
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-workspace --no-build --package repody-fraud

# Layer 2: install repody-common and repody-fraud as non-editable wheels into /opt/venv.
COPY packages/repody-common/src/ ./packages/repody-common/src/
COPY services/fraud/src/ ./services/fraud/src/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv build --wheel --out-dir /tmp/wheels packages/repody-common \
    && uv build --wheel --out-dir /tmp/wheels services/fraud \
    && uv pip install --python /opt/venv/bin/python --no-deps --no-build /tmp/wheels/*.whl \
    && rm -rf /tmp/wheels

FROM runtime-base AS app-runtime

WORKDIR /app

# Root owns the code (read-only to the app); the non-root user only executes it.
COPY --from=build /opt/venv /opt/venv
COPY services/fraud/alembic.ini ./alembic.ini
COPY services/fraud/alembic/ ./alembic/
COPY --chmod=755 services/fraud/scripts/docker-entrypoint.sh ./scripts/docker-entrypoint.sh

ENV PORT=8000 \
    FRAUD_RUN_MIGRATIONS_ON_STARTUP=false

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; port = os.environ.get('PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/v1/healthz/live', timeout=3)"]

ENTRYPOINT ["/app/scripts/docker-entrypoint.sh"]
CMD ["uvicorn", "repody_fraud.main:app", "--host", "0.0.0.0", "--port", "8000"]

# CPU production target (Tier 1 + Tier 2 + ImageHash/pgvector + classical OpenCV/Pillow + ONNX CPU).
FROM app-runtime AS fraud

# Numeric UID/GID so Kubernetes `runAsNonRoot` can verify non-root statically.
USER 10001:10001

ENV FRAUD_WORKER_POOL=fraud-cpu

# Optional GPU / air-gap target extending `app-runtime`.
# Clients can pass FRAUD_EXTRAS (e.g. "torch torchvision onnxruntime-gpu") and an optional
# air-gap/CUDA wheel mirror via FRAUD_TORCH_INDEX_URL, and mount or bake ONNX weights in /app/models.
FROM app-runtime AS fraud-gpu

ARG FRAUD_EXTRAS=""
ARG FRAUD_TORCH_INDEX_URL=""

COPY --from=ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 /uv /tmp/uv
RUN mkdir -p /app/models \
    && chown 10001:10001 /app/models \
    && if [ -n "$FRAUD_EXTRAS" ]; then \
      printf '%s\n' "$FRAUD_EXTRAS" | tr ', ' '\n' | sed '/^$/d' > /tmp/fraud-extras.txt; \
      if [ -n "$FRAUD_TORCH_INDEX_URL" ]; then \
        /tmp/uv pip install --python /opt/venv/bin/python --no-cache --no-build \
          --extra-index-url "$FRAUD_TORCH_INDEX_URL" -r /tmp/fraud-extras.txt; \
      else \
        /tmp/uv pip install --python /opt/venv/bin/python --no-cache --no-build \
          -r /tmp/fraud-extras.txt; \
      fi; \
      rm -f /tmp/fraud-extras.txt; \
    fi \
    && rm -f /tmp/uv

USER 10001:10001

ENV FRAUD_WORKER_POOL=fraud-gpu \
    FRAUD_NEURAL_MODEL_PATH=/app/models/forensic.onnx
