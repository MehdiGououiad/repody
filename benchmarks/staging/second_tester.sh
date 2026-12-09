#!/usr/bin/env bash
# A second staging service account in another client company, for the cross-account tests
# (docs/testing/end-to-end.md, section 5): repody-tester-b, operator and admin in client-repody-test-b.
#
#   benchmarks/staging/second_tester.sh
#
# Staging only. The secret is generated on the server into a file in the test folder (mode 600),
# never into staging's .env, never on a command line, never printed. Safe to run again.
set -euo pipefail

main() {
  tailscale ssh deploy@repody-vps "set -eu
    umask 077
    secret_file=/home/deploy/repody-testrun/.tester-b-secret
    mkdir -p /home/deploy/repody-testrun
    [ -s \$secret_file ] || openssl rand -hex 32 > \$secret_file
    cd /home/deploy/repody-staging
    grep -qx 'DEPLOYMENT_ENVIRONMENT=staging' .env || { echo 'not staging' >&2; exit 1; }
    docker compose --env-file .env --env-file release.env exec -T keycloak sh -eu -c '
      read -r SECRET
      kc=/opt/keycloak/bin/kcadm.sh
      KC_CLI_PASSWORD=\"\$KC_BOOTSTRAP_ADMIN_PASSWORD\" \$kc config credentials \
        --server http://localhost:8080 --realm master --user \"\$KC_BOOTSTRAP_ADMIN_USERNAME\" >/dev/null
      id=\$(\$kc get clients -r repody -q clientId=repody-tester-b --fields id --format csv --noquotes)
      if [ -z \"\$id\" ]; then
        \$kc create clients -r repody -f - <<JSON
{\"clientId\": \"repody-tester-b\", \"name\": \"Repody cross-account test\", \"enabled\": true,
 \"publicClient\": false, \"standardFlowEnabled\": false, \"directAccessGrantsEnabled\": false,
 \"serviceAccountsEnabled\": true, \"fullScopeAllowed\": false, \"secret\": \"\$SECRET\",
 \"protocolMappers\": [
  {\"name\": \"repody-api-audience\", \"protocol\": \"openid-connect\", \"protocolMapper\": \"oidc-audience-mapper\",
   \"config\": {\"included.client.audience\": \"repody-api\", \"access.token.claim\": \"true\", \"id.token.claim\": \"false\"}},
  {\"name\": \"groups\", \"protocol\": \"openid-connect\", \"protocolMapper\": \"oidc-group-membership-mapper\",
   \"config\": {\"full.path\": \"false\", \"access.token.claim\": \"true\", \"id.token.claim\": \"false\", \"claim.name\": \"groups\"}}]}
JSON
        id=\$(\$kc get clients -r repody -q clientId=repody-tester-b --fields id --format csv --noquotes)
      fi
      for name in operator admin; do  # admin holds approval:make and approval:check (Four-Eyes test)
        role=\$(\$kc get roles/\$name -r repody --fields id,name --format csv --noquotes)
        echo \"[{\\\"id\\\":\\\"\${role%%,*}\\\",\\\"name\\\":\\\"\$name\\\"}]\" | \$kc create \"clients/\$id/scope-mappings/realm\" -r repody -f -
        \$kc add-roles -r repody --uusername service-account-repody-tester-b --rolename \$name
      done
      gid=\$(\$kc get groups -r repody -q search=client-repody-test-b --fields id,name --format csv --noquotes | grep \",client-repody-test-b\$\" | cut -d, -f1 || true)
      if [ -z \"\$gid\" ]; then
        \$kc create groups -r repody -s name=client-repody-test-b >/dev/null
        gid=\$(\$kc get groups -r repody -q search=client-repody-test-b --fields id,name --format csv --noquotes | grep \",client-repody-test-b\$\" | cut -d, -f1)
      fi
      uid=\$(\$kc get users -r repody -q username=service-account-repody-tester-b --fields id --format csv --noquotes)
      \$kc update \"users/\$uid/groups/\$gid\" -r repody -n
      echo \"repody-tester-b: operator and admin in client-repody-test-b.\"
    ' < \$secret_file"
}

main "$@"; exit
