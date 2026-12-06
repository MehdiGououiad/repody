#!/usr/bin/env bash
# Run after Core migrations and before the first Core-only staging start.
set -euo pipefail

compose=("$@" --profile retired-idp)
query() {
  local statement="$1"
  "${compose[@]}" exec -T postgres psql -XAt -v ON_ERROR_STOP=1 -U repody -d repody -c "$statement"
}

runs_table="$(query "SELECT to_regclass('public.runs') IS NOT NULL")"
is_idle() {
  [[ "$runs_table" == f ]] ||
    [[ "$(query "SELECT NOT EXISTS (SELECT 1 FROM public.runs WHERE status IN ('queued', 'running'))")" == t ]]
}

if ! is_idle; then
  echo "The original IDP queue must drain before the staging cutover." >&2
  exit 1
fi

api_id="$("${compose[@]}" ps --status running --quiet api)"
if [[ -n "$api_id" ]]; then
  "${compose[@]}" stop api
  # A submission may have committed between the preflight and the API stopping.
  if ! is_idle; then
    "${compose[@]}" start api
    echo "A run reached the original IDP queue during cutover. The API was restarted." >&2
    exit 1
  fi
fi

"${compose[@]}" rm --force --stop api worker migrate
