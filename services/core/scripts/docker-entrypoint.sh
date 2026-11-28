#!/bin/sh
set -e
if [ "${REPODY_CORE_RUN_MIGRATIONS_ON_STARTUP:-false}" = "true" ]; then
  alembic upgrade head
fi
# Read the Hatchet API token from a mounted file when provided (Compose hatchet-token / K8s Secret).
if [ -n "${HATCHET_CLIENT_TOKEN_FILE:-}" ] && [ -r "$HATCHET_CLIENT_TOKEN_FILE" ]; then
  HATCHET_CLIENT_TOKEN="$(cat "$HATCHET_CLIENT_TOKEN_FILE")"
  export HATCHET_CLIENT_TOKEN
fi
exec "$@"
