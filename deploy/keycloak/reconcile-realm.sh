#!/bin/sh
# Idempotently reconcile security-critical realm policy settings from the deployed Keycloak image's
# /opt/keycloak/data/import/realm-repody.json onto an existing `repody` realm.
# Keycloak's `--import-realm` skips existing realms, so updates to realm-repody.production.json
# would otherwise never reach an already-initialized database.
# Safe to run again. Run it on the server, from the stack's directory:
#
#   sh tools/reconcile-realm.sh
#
# Secrets are passed via environment/stdin (never on process argv) so they never appear in `ps`.
set -eu

# Extract only safe realm-level security/UX policy fields (never users, clients, or secret placeholders)
# from the realm JSON baked into the running repody-keycloak container.
policy_json=$(
  docker compose --env-file .env --env-file release.env exec -T keycloak \
    cat /opt/keycloak/data/import/realm-repody.json \
  | python3 -c '
import json, sys

ALLOWED = (
    "sslRequired",
    "registrationAllowed",
    "loginWithEmailAllowed",
    "duplicateEmailsAllowed",
    "resetPasswordAllowed",
    "internationalizationEnabled",
    "supportedLocales",
    "defaultLocale",
    "revokeRefreshToken",
    "refreshTokenMaxReuse",
    "accessTokenLifespan",
    "ssoSessionIdleTimeout",
    "ssoSessionMaxLifespan",
    "bruteForceProtected",
    "failureFactor",
    "waitIncrementSeconds",
    "eventsEnabled",
    "eventsExpiration",
    "enabledEventTypes",
    "adminEventsEnabled",
    "adminEventsDetailsEnabled",
    "passwordPolicy",
)
realm = json.load(sys.stdin)
patch = {k: realm[k] for k in ALLOWED if k in realm}
if not patch:
    raise SystemExit("realm-repody.json contained no reconcilable policy keys")
print(json.dumps(patch))
'
)

required_actions_tsv=$(
  docker compose --env-file .env --env-file release.env exec -T keycloak \
    cat /opt/keycloak/data/import/realm-repody.json \
  | python3 -c '
import json, sys

realm = json.load(sys.stdin)
for action in realm.get("requiredActions") or []:
    alias = action.get("alias")
    if not alias:
        continue
    payload = {
        k: action[k]
        for k in ("alias", "name", "providerId", "enabled", "defaultAction", "priority")
        if k in action
    }
    print(f"{alias}\t{json.dumps(payload)}")
'
)

POLICY_JSON="$policy_json" REQUIRED_ACTIONS_TSV="$required_actions_tsv" \
  docker compose --env-file .env --env-file release.env exec -T \
  -e POLICY_JSON -e REQUIRED_ACTIONS_TSV keycloak \
  sh -eu -c "$(cat <<'KCADM'
kc=/opt/keycloak/bin/kcadm.sh
KC_CLI_PASSWORD="$KC_BOOTSTRAP_ADMIN_PASSWORD" $kc config credentials \
  --server http://localhost:8080 --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME" >/dev/null

printf '%s\n' "$POLICY_JSON" | $kc update realms/repody -f - >/dev/null

if [ -n "${REQUIRED_ACTIONS_TSV:-}" ]; then
  printf '%s\n' "$REQUIRED_ACTIONS_TSV" | while IFS="$(printf '\t')" read -r alias payload; do
    [ -n "$alias" ] || continue
    case "$alias" in
      *[!A-Za-z0-9_-]*) echo "Invalid required action alias: $alias" >&2; exit 1 ;;
    esac
    printf '%s\n' "$payload" | $kc update "authentication/required-actions/$alias" -r repody -f - >/dev/null
  done
fi

echo "repody realm policy reconciled."
KCADM
)"
