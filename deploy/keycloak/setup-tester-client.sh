#!/bin/sh
# The smoke test's account (deploy/vps/smoke_test.py): a Keycloak service account, repody-tester,
# in its own client company (group client-repody-test) with the operator role. It signs in with
# client credentials (no password, no browser) and sees only its own company's work.
# Safe to run again. Run it on the server, from the stack's directory:
#
#   sh tools/setup-tester-client.sh
#
# Secrets are passed via environment/stdin (never on process argv) so they never appear in `ps`.
set -eu

secret_in_env() {
  if ! grep -q "^$1=." .env; then
    sed -i "/^$1=/d" .env
    printf '%s=%s\n' "$1" "$(openssl rand -hex 32)" >> .env
    echo "$1 created in .env" >&2
  fi
  grep "^$1=" .env | cut -d= -f2-
}

secret=$(secret_in_env TESTER_CLIENT_SECRET)
ui_email=""
ui_password=""
if grep -qx 'DEPLOYMENT_ENVIRONMENT=staging' .env; then
  ui_email="tester@$(grep '^APP_HOST=' .env | cut -d= -f2-)"
  ui_password=$(secret_in_env UI_TESTER_PASSWORD)
fi

SECRET="$secret" UI_EMAIL="$ui_email" UI_PASSWORD="$ui_password" \
  docker compose --env-file .env --env-file release.env exec -T \
  -e SECRET -e UI_EMAIL -e UI_PASSWORD keycloak \
  sh -eu -c "$(cat <<'KCADM'
kc=/opt/keycloak/bin/kcadm.sh
# A CSV lookup must resolve to one local Keycloak ID before it enters an admin path.
require_id() {
  case "$1" in
    ''|*[!A-Za-z0-9_-]*) echo "Expected one Keycloak ID for $2." >&2; exit 1 ;;
  esac
}
# Pass admin password via Keycloak 26's native KC_CLI_PASSWORD env var (never --password on argv).
KC_CLI_PASSWORD="$KC_BOOTSTRAP_ADMIN_PASSWORD" $kc config credentials \
  --server http://localhost:8080 --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME" >/dev/null

id=$($kc get clients -r repody -q clientId=repody-tester --fields id --format csv --noquotes)
if [ -z "$id" ]; then
  # Pass client secret in JSON via stdin (-f -), never -s secret=... on argv.
  $kc create clients -r repody -f - <<JSON
{
  "clientId": "repody-tester",
  "name": "Repody smoke test",
  "enabled": true,
  "publicClient": false,
  "standardFlowEnabled": false,
  "implicitFlowEnabled": false,
  "directAccessGrantsEnabled": false,
  "serviceAccountsEnabled": true,
  "fullScopeAllowed": false,
  "secret": "$SECRET",
  "protocolMappers": [
    {
      "name": "repody-api-audience",
      "protocol": "openid-connect",
      "protocolMapper": "oidc-audience-mapper",
      "config": {
        "included.client.audience": "repody-api",
        "access.token.claim": "true",
        "id.token.claim": "false"
      }
    },
    {
      "name": "groups",
      "protocol": "openid-connect",
      "protocolMapper": "oidc-group-membership-mapper",
      "config": {
        "full.path": "false",
        "access.token.claim": "true",
        "id.token.claim": "false",
        "claim.name": "groups"
      }
    }
  ]
}
JSON
  id=$($kc get clients -r repody -q clientId=repody-tester --fields id --format csv --noquotes)
  require_id "$id" "new tester client"
  echo "Created the repody-tester client."
else
  require_id "$id" "tester client"
  $kc update "clients/$id" -r repody -f - <<JSON
{"secret": "$SECRET"}
JSON
  echo "repody-tester exists: its secret is set again."
fi

uid=$($kc get "clients/$id/service-account-user" -r repody --fields id --format csv --noquotes)
require_id "$uid" "tester service account"
# On staging it is also an admin of its company: the test plan publishes the workflows it measures.
for name in operator ${UI_EMAIL:+admin}; do
  role=$($kc get "roles/$name" -r repody --fields id,name --format csv --noquotes)
  echo "[{\"id\":\"${role%%,*}\",\"name\":\"$name\"}]" | $kc create "clients/$id/scope-mappings/realm" -r repody -f -
  $kc add-roles -r repody --uid "$uid" --rolename "$name"
done
gid=$($kc get groups -r repody -q search=client-repody-test --fields id,name --format csv --noquotes | grep ',client-repody-test$' | cut -d, -f1 || true)
if [ -z "$gid" ]; then
  $kc create groups -r repody -s name=client-repody-test >/dev/null
  gid=$($kc get groups -r repody -q search=client-repody-test --fields id,name --format csv --noquotes | grep ',client-repody-test$' | cut -d, -f1)
fi
require_id "$gid" "tester group"
$kc update "users/$uid/groups/$gid" -r repody -n
echo "repody-tester: operator in client-repody-test."

if [ -n "$UI_EMAIL" ]; then
  uid=$($kc get users -r repody -q "email=$UI_EMAIL" -q exact=true --fields id --format csv --noquotes)
  if [ -z "$uid" ]; then
    # Set the initial credential atomically. Reapplying it on every deploy
    # violates password history and can interrupt a tester's active session.
    uid=$($kc create users -r repody -i -f - -s "username=$UI_EMAIL" -s "email=$UI_EMAIL" \
      -s emailVerified=true -s enabled=true -s firstName=UI -s lastName=Tester <<JSON
{"credentials":[{"type":"password","value":"$UI_PASSWORD","temporary":false}]}
JSON
    )
  fi
  require_id "$uid" "UI tester"
  $kc add-roles -r repody --uid "$uid" --rolename operator
  $kc update "users/$uid/groups/$gid" -r repody -n
  echo "$UI_EMAIL: operator in client-repody-test (password: UI_TESTER_PASSWORD in .env)."
fi
KCADM
)"
