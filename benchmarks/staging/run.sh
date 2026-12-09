#!/usr/bin/env bash
# Run a test-plan harness on staging, inside staging's own network (docs/testing/end-to-end.md).
#
#   benchmarks/staging/run.sh fraud benchmarks/corpus/.data/fraud --partition holdout > benchmark-reports/fraud.json
#   benchmarks/staging/run.sh idp benchmarks/corpus/.data/idp --only payslips --limit 5 > benchmark-reports/idp.json
#   benchmarks/staging/run.sh hostile benchmarks/corpus/.data/hostile > benchmark-reports/hostile.json
#   benchmarks/staging/run.sh cleanup benchmarks/corpus/.data/hostile   # after hostile or abuse: they leave runs waiting for review
#   ACCOUNTS=client-repody-test,client-repody-test-b,client-repody-test-c \
#     benchmarks/staging/run.sh replay benchmarks/corpus/.data/replay > benchmark-reports/replay.json   # section 9
#
# Staging sits behind Cloudflare Access, so the harness runs on the server: the corpus folder and the
# harness are copied to $REMOTE, then run in a throwaway container from staging's core-api image on
# staging's network, as the tester account (client credentials; the secret is read from staging's
# .env into the container's environment and never printed). Credits are topped up first.
#
# Each corpus gets its own folder on the server, uploaded again only when its files changed, so two
# runs on different corpora do not touch each other's files. The body is one function, so bash
# reads the whole script before running it: editing this file cannot break a run in progress.
set -euo pipefail

main() {
  local host=deploy@repody-vps staging=/home/deploy/repody-staging remote=/home/deploy/repody-testrun
  local here kind corpus harness options name digest run
  here=$(cd "$(dirname "$0")" && pwd)
  kind=${1:?usage: run.sh fraud|idp|hostile|abuse|cleanup|replay|races|slots <corpus folder with manifest.json> [harness options]}
  corpus=${2:?corpus folder}
  shift 2

  case $kind in
    fraud) harness=$here/../fraud/evaluate.py; options="--api-base http://core-api:8000/v1/fraud/" ;;
    idp) harness=$here/../idp/evaluate.py; options="--api-base http://core-api:8000/v1" ;;
    hostile) harness=$here/hostile.py; options="--api-base http://core-api:8000/v1" ;;
    abuse) harness=$here/abuse.py; options="--api-base http://core-api:8000/v1" ;;
    cleanup) harness=$here/cleanup.py; options="--api-base http://core-api:8000/v1" ;;
    replay) harness=$here/replay.py; options="--api-base http://core-api:8000/v1" ;;
    races) harness=$here/races.py; options="--api-base http://core-api:8000/v1" ;;
    slots) harness=$here/slots.py; options="--api-base http://core-api:8000/v1" ;;
    *) echo "unknown harness: $kind" >&2; exit 2 ;;
  esac

  name=$(basename "$corpus")
  digest=$(cd "$corpus" && find . -type f -printf '%P %s %T@\n' | sort | sha256sum | cut -c1-16)
  if [[ $(tailscale ssh "$host" "cat $remote/corpus/$name/.digest 2>/dev/null" || true) != "$digest" ]]; then
    echo "uploading $name ($(du -sh "$corpus" | cut -f1))" >&2
    tar -C "$corpus" -cz . | tailscale ssh "$host" \
      "rm -rf $remote/corpus/$name && mkdir -p $remote/corpus/$name && tar -C $remote/corpus/$name -xz && echo $digest > $remote/corpus/$name/.digest"
  fi
  # Harness and workflows go to a folder for this run, so a later run cannot change them under it.
  run=$kind-$(date +%s)-$$
  tailscale ssh "$host" "mkdir -p $remote/runs/$run && cat > $remote/runs/$run/harness.py" < "$harness"
  tar -C "$here/../idp/workflows" -cz . | tailscale ssh "$host" "mkdir -p $remote/runs/$run/workflows && tar -C $remote/runs/$run/workflows -xz"
  tailscale ssh "$host" "cd $staging && docker compose --env-file .env --env-file release.env exec -T -e CREDITS=${CREDITS:-2000} -e ACCOUNTS=${ACCOUNTS:-client-repody-test} core-api python -" < "$here/top_up.py" >&2

  if [[ $kind == idp || $kind == replay || $kind == races ]]; then options+=" --workflows /work/runs/$run/workflows"; fi
  tailscale ssh "$host" "cd $staging \
    && export REPODY_OIDC_CLIENT_SECRET=\$(grep '^TESTER_CLIENT_SECRET=' .env | cut -d= -f2-) \
    && export REPODY_TESTER_B_SECRET=\$(cat $remote/.tester-b-secret 2>/dev/null || true) \
    && secret_env= && for f in $remote/.secrets/*; do [ -f \$f ] || continue; n=REPODY_SECRET_\$(basename \$f | tr a-z- A-Z_); export \$n=\$(cat \$f); secret_env=\"\$secret_env -e \$n\"; done \
    && image=\$(docker inspect -f '{{.Config.Image}}' repody-staging-core-api-1) \
    && docker run --rm --network repody-staging_default -v $remote:/work:ro \
         -e REPODY_OIDC_CLIENT_SECRET -e REPODY_TESTER_B_SECRET \$secret_env \
         -e REPODY_OIDC_TOKEN_URL=http://keycloak:8080/realms/repody/protocol/openid-connect/token \
         \"\$image\" python /work/runs/$run/harness.py /work/corpus/$name/manifest.json \
         $options --build \"\$image\" $*"
}

main "$@"; exit  # one line: bash has read it whole before main runs, so edits cannot break it
