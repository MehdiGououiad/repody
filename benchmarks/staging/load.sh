#!/usr/bin/env bash
# Run the k6 API load (load.js) on staging's network while recording the server (test plan, section 8).
#
#   STAGE_SECONDS=120 benchmarks/staging/load.sh > benchmark-reports/load.txt 2> benchmark-reports/load-server.txt
#
# Staging only: k6 runs in a throwaway container on repody-staging_default as the tester account
# (secret read from staging's .env into the environment, never printed). Every 10 s the server's
# containers (production's included: they share the server) and staging's Postgres connection count
# are written to stderr.
set -euo pipefail

main() {
  local host=deploy@repody-vps staging=/home/deploy/repody-staging remote=/home/deploy/repody-testrun
  local here run
  here=$(cd "$(dirname "$0")" && pwd)
  run=$remote/runs/load-$(date +%s)-$$
  tailscale ssh "$host" "mkdir -p $run && cat > $run/load.js" < "$here/load.js"
  printf '%%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj 2 0 obj<</Type/Pages/Kids[]/Count 0>>endobj\ntrailer<</Root 1 0 R>>\n%%%%EOF\n' |
    tailscale ssh "$host" "cat > $run/load.pdf"
  tailscale ssh "$host" "cat > $run/watch.sh" <<'WATCH'
while sleep 10; do
  date -u +%T
  docker stats --no-stream --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}}' | grep -E 'core|worker|postgres|hatchet|keycloak|seaweed'
  echo "pg_connections $(docker exec repody-staging-postgres-1 sh -c 'psql -U "$POSTGRES_USER" -d repody_core -tAc "select count(*) from pg_stat_activity"')"
done
WATCH
  tailscale ssh "$host" "cd $staging \
    && export SECRET=\$(grep '^TESTER_CLIENT_SECRET=' .env | cut -d= -f2-) \
    && { sh $run/watch.sh >&2 & watcher=\$!; } \
    && docker run --rm --network repody-staging_default -v $run:/work:ro -e SECRET \
         -e API_BASE=http://core-api:8000/v1 -e STAGE_SECONDS=${STAGE_SECONDS:-120} \
         -e TOKEN_URL=http://keycloak:8080/realms/repody/protocol/openid-connect/token \
         grafana/k6:2.4.0 run --quiet /work/load.js; status=\$?; kill \$watcher; exit \$status"
}

main "$@"; exit  # one line: bash has read it whole before main runs, so edits cannot break it
