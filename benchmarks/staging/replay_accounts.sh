#!/usr/bin/env bash
# Staging identities for the production-day replay (docs/testing/end-to-end.md, section 9):
#   repody-tester-c      operator in client-repody-test-c (the third account)
#   repody-reviewer-a/b/c  checker in client-repody-test, -test-b and -test-c (the Checker of Four-Eyes;
#                          each account's operator is its Maker)
# Run benchmarks/staging/second_tester.sh first: it makes repody-tester-b in client-repody-test-b.
#
#   benchmarks/staging/replay_accounts.sh
#   benchmarks/staging/replay_accounts.sh repody-tester-d:client-repody-test-d:operator \
#     repody-reviewer-b2:client-repody-test-b:checker     # extra identities for races.py
#
# Staging only. Each secret is generated on the server into /home/deploy/repody-testrun/.secrets/<client>
# (mode 600), never into staging's .env, never on a command line, never printed. Safe to run again.
set -euo pipefail

main() {
  local entry client group role entries=("$@")
  [[ ${#entries[@]} -gt 0 ]] || entries=(
    repody-tester-c:client-repody-test-c:operator
    repody-reviewer-a:client-repody-test:checker
    repody-reviewer-b:client-repody-test-b:checker
    repody-reviewer-c:client-repody-test-c:checker
  )
  for entry in "${entries[@]}"; do
    IFS=: read -r client group role <<<"$entry"
    tailscale ssh deploy@repody-vps "set -eu
      umask 077
      dir=/home/deploy/repody-testrun/.secrets
      mkdir -p \$dir
      [ -s \$dir/$client ] || openssl rand -hex 32 > \$dir/$client
      cd /home/deploy/repody-staging
      grep -qx 'DEPLOYMENT_ENVIRONMENT=staging' .env || { echo 'not staging' >&2; exit 1; }
      docker compose --env-file .env --env-file release.env exec -T keycloak sh -eu -c '
        read -r SECRET
        kc=/opt/keycloak/bin/kcadm.sh
        KC_CLI_PASSWORD=\"\$KC_BOOTSTRAP_ADMIN_PASSWORD\" \$kc config credentials \
          --server http://localhost:8080 --realm master --user \"\$KC_BOOTSTRAP_ADMIN_USERNAME\" >/dev/null
        id=\$(\$kc get clients -r repody -q clientId=$client --fields id --format csv --noquotes)
        if [ -z \"\$id\" ]; then
          \$kc create clients -r repody -f - <<JSON
{\"clientId\": \"$client\", \"name\": \"Repody replay test\", \"enabled\": true,
 \"publicClient\": false, \"standardFlowEnabled\": false, \"directAccessGrantsEnabled\": false,
 \"serviceAccountsEnabled\": true, \"fullScopeAllowed\": false, \"secret\": \"\$SECRET\",
 \"protocolMappers\": [
  {\"name\": \"repody-api-audience\", \"protocol\": \"openid-connect\", \"protocolMapper\": \"oidc-audience-mapper\",
   \"config\": {\"included.client.audience\": \"repody-api\", \"access.token.claim\": \"true\", \"id.token.claim\": \"false\"}},
  {\"name\": \"groups\", \"protocol\": \"openid-connect\", \"protocolMapper\": \"oidc-group-membership-mapper\",
   \"config\": {\"full.path\": \"false\", \"access.token.claim\": \"true\", \"id.token.claim\": \"false\", \"claim.name\": \"groups\"}}]}
JSON
          id=\$(\$kc get clients -r repody -q clientId=$client --fields id --format csv --noquotes)
        fi
        role=\$(\$kc get roles/$role -r repody --fields id,name --format csv --noquotes)
        echo \"[{\\\"id\\\":\\\"\${role%%,*}\\\",\\\"name\\\":\\\"$role\\\"}]\" | \$kc create \"clients/\$id/scope-mappings/realm\" -r repody -f -
        \$kc add-roles -r repody --uusername service-account-$client --rolename $role
        gid=\$(\$kc get groups -r repody -q search=$group --fields id,name --format csv --noquotes | grep \",$group\$\" | cut -d, -f1 || true)
        if [ -z \"\$gid\" ]; then
          \$kc create groups -r repody -s name=$group >/dev/null
          gid=\$(\$kc get groups -r repody -q search=$group --fields id,name --format csv --noquotes | grep \",$group\$\" | cut -d, -f1)
        fi
        uid=\$(\$kc get users -r repody -q username=service-account-$client --fields id --format csv --noquotes)
        \$kc update \"users/\$uid/groups/\$gid\" -r repody -n
        echo \"$client: $role in $group.\"
      ' < \$dir/$client"
  done
}

main "$@"; exit  # one line: bash has read it whole before main runs, so edits cannot break it
