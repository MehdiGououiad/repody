#!/usr/bin/env bash
# Run a UI test plan script (docs/testing/ux.md) against staging, from the server.
#
#   benchmarks/staging/ux.sh explore                 # every page, per persona and language
#   PERSONAS=tester LANGS=fr benchmarks/staging/ux.sh explore
#   benchmarks/staging/ux.sh test [playwright args]  # the flow specs in benchmarks/staging/ux/
#   benchmarks/staging/ux.sh fetch                   # copy the results to benchmark-reports/ux/
#
# Staging is behind Cloudflare Access: the browser sends the UI tests' service token (stored on the
# server in repody-testrun/.access, mode 600). Passwords: tester's from staging's .env
# (UI_TESTER_PASSWORD), the others from repody-testrun/.ux (benchmarks/staging/ux_accounts.sh). Nothing
# secret is printed or written to the results.
set -euo pipefail

main() {
  local host=deploy@repody-vps remote=/home/deploy/repody-testrun here kind
  here=$(cd "$(dirname "$0")" && pwd)
  kind=${1:?usage: ux.sh explore|test|fetch}
  shift
  if [[ $kind == fetch ]]; then
    mkdir -p "$here/../../benchmark-reports/ux"
    tailscale ssh "$host" "tar -C $remote/ux/out -cz ." | tar -C "$here/../../benchmark-reports/ux" -xz
    return
  fi
  tar -C "$here/ux" -cz . | tailscale ssh "$host" "mkdir -p $remote/ux/src && rm -rf $remote/ux/src/* && tar -C $remote/ux/src -xz"
  local cmd
  case $kind in
    explore) cmd="node explore.mjs" ;;
    test) cmd="npx playwright test -c playwright.config.mjs $*" ;;
    *) echo "unknown: $kind" >&2; exit 2 ;;
  esac
  tailscale ssh "$host" "cd /home/deploy/repody-staging \
    && export APP_HOST=\$(grep '^APP_HOST=' .env | cut -d= -f2-) AUTH_HOST=\$(grep '^AUTH_HOST=' .env | cut -d= -f2-) \
    && export UI_PW=\$(grep '^UI_TESTER_PASSWORD=' .env | cut -d= -f2-) \
    && export CF_ID=\$(cat $remote/.access/client-id) CF_SECRET=\$(cat $remote/.access/client-secret) \
    && mkdir -p $remote/ux/out $remote/ux/node_modules \
    && docker run --rm --ipc=host -e APP_HOST -e AUTH_HOST -e UI_PW -e CF_ID -e CF_SECRET \
         -e PERSONAS=${PERSONAS:-} -e LANGS=${LANGS:-} -e VIEWPORTS=${VIEWPORTS:-} \
         -v $remote/ux/src:/work -v $remote/ux/node_modules:/work/node_modules -v $remote/ux/out:/out \
         -v $remote/.ux:/ux:ro -w /work mcr.microsoft.com/playwright:v1.65.1-noble \
         sh -c '[ -d node_modules/@axe-core/playwright ] || npm i -s --no-save @playwright/test@1.65.1 @axe-core/playwright@4.11.0 >/dev/null 2>&1; $cmd'"
}

main "$@"; exit
