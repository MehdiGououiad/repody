#!/usr/bin/env bash
# Run a test-plan harness on staging, inside staging's own network (docs/TEST-PLAN.md).
#
#   benchmarks/staging/run.sh fraud benchmarks/corpus/.data/fraud --partition holdout > benchmark-reports/fraud.json
#   benchmarks/staging/run.sh idp benchmarks/corpus/.data/idp --only payslips --limit 5 > benchmark-reports/idp.json
#
# Staging sits behind Cloudflare Access, so the harness runs on the server: the corpus folder and the
# harness are copied to $REMOTE, then run in a throwaway container from staging's core-api image on
# staging's network, as the tester account (client credentials; the secret is read from staging's
# .env into the container's environment and never printed). Credits are topped up first.
set -euo pipefail

HOST=deploy@repody-vps
STAGING=/home/deploy/repody-staging
REMOTE=/home/deploy/repody-testrun
here=$(cd "$(dirname "$0")" && pwd)

kind=${1:?usage: run.sh fraud|idp <corpus folder with manifest.json> [harness options]}
corpus=${2:?corpus folder}
shift 2

case $kind in
  fraud) harness=$here/../fraud/evaluate.py; options="--api-base http://core-api:8000/v1/fraud/" ;;
  idp) harness=$here/../idp/evaluate.py; options="--api-base http://core-api:8000/v1 --workflows /work/workflows" ;;
  *) echo "unknown harness: $kind" >&2; exit 2 ;;
esac

tar -C "$corpus" -cz . | tailscale ssh "$HOST" "rm -rf $REMOTE/$kind && mkdir -p $REMOTE/$kind $REMOTE/bin && tar -C $REMOTE/$kind -xz"
tailscale ssh "$HOST" "cat > $REMOTE/bin/$kind.py" < "$harness"
tar -C "$here/../idp/workflows" -cz . | tailscale ssh "$HOST" "rm -rf $REMOTE/workflows && mkdir -p $REMOTE/workflows && tar -C $REMOTE/workflows -xz"
tailscale ssh "$HOST" "cd $STAGING && docker compose --env-file .env --env-file release.env exec -T -e CREDITS=\${CREDITS:-2000} core-api python -" < "$here/top_up.py" >&2

tailscale ssh "$HOST" "cd $STAGING \
  && export REPODY_OIDC_CLIENT_SECRET=\$(grep '^TESTER_CLIENT_SECRET=' .env | cut -d= -f2-) \
  && image=\$(docker inspect -f '{{.Config.Image}}' repody-staging-core-api-1) \
  && docker run --rm --network repody-staging_default -v $REMOTE:/work:ro \
       -e REPODY_OIDC_CLIENT_SECRET \
       -e REPODY_OIDC_TOKEN_URL=http://keycloak:8080/realms/repody/protocol/openid-connect/token \
       \"\$image\" python /work/bin/$kind.py /work/$kind/manifest.json \
       $options --build \"\$image\" $*"
