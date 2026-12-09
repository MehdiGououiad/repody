#!/usr/bin/env bash
# Kill one staging service during a test run (docs/testing/end-to-end.md, section 7), then bring it back.
#
#   benchmarks/staging/chaos.sh <service> <seconds before the kill> [seconds down]
#   e.g. benchmarks/staging/chaos.sh idp-worker 40 0
#
# Staging only: the container name is always repody-staging-<service>-1, and the service must be one
# of the names below. SIGKILL, so the service gets no chance to finish its work. After [seconds down]
# (default 0) the container is started again if Docker's restart policy has not already done it.
set -euo pipefail

main() {
  local service=${1:?service} delay=${2:?seconds before the kill} down=${3:-0}
  case $service in
    idp-worker | fraud-worker | core-worker | core-api | hatchet-lite | seaweedfs | postgres | keycloak) ;;
    *) echo "unknown staging service: $service" >&2; exit 2 ;;
  esac
  sleep "$delay"
  tailscale ssh deploy@repody-vps "set -eu
    c=repody-staging-$service-1
    echo \"\$(date -u +%T) kill \$c\"
    docker kill --signal KILL \$c >/dev/null
    sleep $down
    for _ in \$(seq 30); do
      [ \"\$(docker inspect -f '{{.State.Running}}' \$c)\" = true ] && break
      docker start \$c >/dev/null 2>&1 || true
      sleep 2
    done
    echo \"\$(date -u +%T) \$c running=\$(docker inspect -f '{{.State.Running}}' \$c) restarts=\$(docker inspect -f '{{.RestartCount}}' \$c)\""
}

main "$@"; exit
