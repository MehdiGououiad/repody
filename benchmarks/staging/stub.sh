#!/usr/bin/env bash
# Point staging's idp-worker at model_stub.py (no GPU) for a pipeline load test, then back at Modal.
#
#   benchmarks/staging/stub.sh on [worker slots]   # default: staging's own IDP_WORKER_CONCURRENCY
#   benchmarks/staging/stub.sh off                 # recreate idp-worker from the stack's compose.yaml
#   benchmarks/staging/stub.sh status
#
# Staging only, and never through .env: a Compose override recreates idp-worker alone (--no-deps)
# with IDP_INFERENCE_BASE_URL=http://model-stub:8080/v1. "off" recreates it from the stack's files,
# so the Modal URL comes back from .env as it was. A deploy in between also restores it.
# Do not merge to master while it is on: the deploy would recreate idp-worker under the load.
set -euo pipefail

main() {
  local host=deploy@repody-vps staging=/home/deploy/repody-staging stub=/home/deploy/repody-testrun/stub
  local here action=${1:?usage: stub.sh on [slots]|off|status} slots=${2:-}
  here=$(cd "$(dirname "$0")" && pwd)
  case $action in
    on)
      tailscale ssh "$host" "mkdir -p $stub && cat > $stub/model_stub.py" < "$here/model_stub.py"
      tailscale ssh "$host" "set -eu
        cd $staging
        grep -qx 'DEPLOYMENT_ENVIRONMENT=staging' .env || { echo 'not staging' >&2; exit 1; }
        image=\$(docker inspect -f '{{.Config.Image}}' repody-staging-core-api-1)
        slots='${slots}'
        cat > $stub/compose.stub.yaml <<YAML
services:
  model-stub:
    image: \$image
    entrypoint: [\"python\", \"/stub/model_stub.py\"]
    volumes: [\"$stub:/stub:ro\"]
    restart: \"no\"
  idp-worker:
    environment:
      IDP_INFERENCE_BASE_URL: http://model-stub:8080/v1
YAML
        if [ -n \"\$slots\" ]; then printf '      IDP_WORKER_CONCURRENCY: \"%s\"\n' \"\$slots\" >> $stub/compose.stub.yaml; fi
        docker compose --env-file .env --env-file release.env -f compose.yaml -f $stub/compose.stub.yaml \
          up -d --no-deps model-stub idp-worker
        docker exec repody-staging-idp-worker-1 printenv IDP_INFERENCE_BASE_URL IDP_WORKER_CONCURRENCY"
      ;;
    off)
      tailscale ssh "$host" "set -eu
        cd $staging
        docker compose --env-file .env --env-file release.env up -d --no-deps idp-worker
        docker rm -f repody-staging-model-stub-1 >/dev/null 2>&1 || true
        url=\$(docker exec repody-staging-idp-worker-1 printenv IDP_INFERENCE_BASE_URL)
        case \$url in https://*) echo 'idp-worker is back on the model server (https)' ;; *) echo 'idp-worker is NOT on the model server' >&2; exit 1 ;; esac"
      ;;
    status)
      tailscale ssh "$host" "docker exec repody-staging-idp-worker-1 printenv IDP_INFERENCE_BASE_URL | cut -c1-24
        docker logs --tail 2 repody-staging-model-stub-1 2>&1 || true"
      ;;
    *) echo "usage: stub.sh on [slots]|off|status" >&2; exit 2 ;;
  esac
}

main "$@"; exit  # one line: bash has read it whole before main runs, so edits cannot break it
