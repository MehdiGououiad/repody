#!/bin/sh
set -e
# Preload jemalloc (arch-agnostic) so OpenCV/ONNX/PDFium native buffers return to the OS.
if [ -z "${LD_PRELOAD:-}" ]; then
  for lib in /usr/lib/*-linux-gnu/libjemalloc.so.2 /usr/lib/libjemalloc.so.2; do
    if [ -r "$lib" ]; then
      export LD_PRELOAD="$lib"
      export MALLOC_CONF="${MALLOC_CONF:-dirty_decay_ms:5000,muzzy_decay_ms:5000}"
      break
    fi
  done
fi
if [ "${FRAUD_RUN_MIGRATIONS_ON_STARTUP:-false}" = "true" ]; then
  alembic upgrade head
fi
# Read the Hatchet API token from a mounted file when provided (Compose hatchet-token / K8s Secret).
if [ -n "${HATCHET_CLIENT_TOKEN_FILE:-}" ] && [ -r "$HATCHET_CLIENT_TOKEN_FILE" ]; then
  HATCHET_CLIENT_TOKEN="$(cat "$HATCHET_CLIENT_TOKEN_FILE")"
  export HATCHET_CLIENT_TOKEN
fi
exec "$@"
