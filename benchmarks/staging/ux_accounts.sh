#!/usr/bin/env bash
# Staging only: the people the UI test plan signs in as (docs/TEST-PLAN-UX.md), beside
# tester@<app host>, the operator that tools/setup-tester-client.sh makes.
#
#   benchmarks/staging/ux_accounts.sh
#
#   ux-checker@<app host>  checker in client-repody-test     (the second person for Four-Eyes)
#   ux-admin@<app host>    admin in client-repody-test       (the client admin)
#   ux-viewer@<app host>   viewer in client-repody-test      (read-only)
#   ux-other@<app host>    operator in client-repody-test-b  (another company, for isolation checks)
#
# Each password is random, kept on the server in /home/deploy/repody-testrun/.ux/<name> (mode 600) and
# passed to Keycloak on stdin, never on a command line and never printed. Safe to run again.
set -euo pipefail

host=deploy@repody-vps
tailscale ssh "$host" 'bash -s' <<'REMOTE'
set -euo pipefail
cd /home/deploy/repody-staging
grep -qx 'DEPLOYMENT_ENVIRONMENT=staging' .env || { echo "not staging" >&2; exit 1; }
app=$(grep '^APP_HOST=' .env | cut -d= -f2-)
store=/home/deploy/repody-testrun/.ux
umask 077
mkdir -p "$store"
for spec in checker:checker:client-repody-test admin:admin:client-repody-test \
  viewer:viewer:client-repody-test other:operator:client-repody-test-b; do
  IFS=: read -r name role group <<<"$spec"
  [ -s "$store/$name" ] || openssl rand -base64 24 | tr -d '/+=\n' > "$store/$name"
  { printf 'EMAIL=ux-%s@%s\nROLE=%s\nGROUP=%s\nPASSWORD=' "$name" "$app" "$role" "$group"; cat "$store/$name"; echo; } |
    docker compose --env-file .env --env-file release.env exec -T keycloak sh -eu -c '
      while IFS="=" read -r k v; do export "$k=$v"; done
      kc=/opt/keycloak/bin/kcadm.sh
      KC_CLI_PASSWORD="$KC_BOOTSTRAP_ADMIN_PASSWORD" $kc config credentials \
        --server http://localhost:8080 --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME" >/dev/null
      gid=$($kc get groups -r repody -q search="$GROUP" --fields id,name --format csv --noquotes | grep ",$GROUP\$" | cut -d, -f1)
      [ -n "$gid" ] || { echo "no group $GROUP" >&2; exit 1; }
      uid=$($kc get users -r repody -q "email=$EMAIL" -q exact=true --fields id --format csv --noquotes)
      if [ -z "$uid" ]; then
        $kc create users -r repody -s "username=$EMAIL" -s "email=$EMAIL" -s emailVerified=true \
          -s enabled=true -s firstName=UX -s "lastName=$ROLE" >/dev/null
        uid=$($kc get users -r repody -q "email=$EMAIL" -q exact=true --fields id --format csv --noquotes)
        # Set once: the realm refuses a password equal to one of the last three.
        printf "{\"type\":\"password\",\"value\":\"%s\",\"temporary\":false}" "$PASSWORD" |
          $kc update "users/$uid/reset-password" -r repody -f -
      fi
      $kc update "users/$uid" -r repody -s "requiredActions=[]"
      $kc add-roles -r repody --uid "$uid" --rolename "$ROLE"
      $kc update "users/$uid/groups/$gid" -r repody -n
      echo "$EMAIL: $ROLE in $GROUP"'
done
REMOTE
