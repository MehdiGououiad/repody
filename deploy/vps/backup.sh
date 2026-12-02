#!/usr/bin/env bash
# Off-site backups of a stack (deploy/vps/README.md, "Backups"): every Postgres database
# (Repody, Keycloak, Hatchet, plus Core/Fraud when modular staging runs) and the uploaded
# documents (SeaweedFS), encrypted by restic into object storage (Cloudflare R2). Run it from
# the stack's directory, as deploy:
#
#   bash tools/backup.sh                        back up now, then keep 7 daily, 4 weekly, 12 monthly
#   bash tools/backup.sh check                  verify the repository and 5% of its data
#   bash tools/backup.sh restore-test           restore Postgres and documents in isolation
#   bash tools/backup.sh restore-test --modules also restore the Core/Fraud snapshot when offline
#
# Its settings live outside the stack, in ~/.config/repody-backup.env (mode 600):
#   RESTIC_REPOSITORY=s3:https://<account>.r2.cloudflarestorage.com/repody-backups
#   RESTIC_PASSWORD=...           the encryption key: keep a copy off the server, or the
#                                 backups cannot be read after the server is gone
#   AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=...   an R2 token for that bucket only
#   HEALTHCHECK_URL=...           optional: pinged after a good backup, /fail after a bad one
# restic runs from its image (pinned below): nothing is installed on the server.
set -euo pipefail

IMAGE="restic/restic:0.19.1@sha256:136600b6ff6843d61d355f7f71f460a166429f35de6fd11b568fece3c9a4d510"
# The restore test loads the dump into the same Postgres the stack runs (compose.yaml).
POSTGRES_IMAGE="postgres:18.7-alpine@sha256:b6972e1115a4ff8eba5d7f7d19184926d1e16d7d1136ae1e1a7ebf286da0f015"
MODULE_POSTGRES_IMAGE="pgvector/pgvector:0.8.7-pg18-trixie@sha256:ab49524d18df7200b74ac9a475e1db6297fc1eb57da4c214c63d10ecc4b754fa"
CONFIG="${HOME}/.config/repody-backup.env"
[ -s "${CONFIG}" ] || { echo "Create ${CONFIG} first (see the top of this script)." >&2; exit 1; }
# shellcheck disable=SC1090
HEALTHCHECK_URL="$(. "${CONFIG}" && echo "${HEALTHCHECK_URL:-}")"

project="$(grep '^COMPOSE_PROJECT_NAME=' .env | cut -d= -f2- || true)"
project="${project:-repody}"
compose=(docker compose --env-file .env --env-file release.env)
work="$(mktemp -d "${HOME}/.repody-backup.XXXXXX")"
restore_db=
cleanup() {
  if [[ -n "${restore_db}" ]]; then docker rm -f "${restore_db}" > /dev/null 2>&1 || true; fi
  rm -rf "${work}"
}
trap cleanup EXIT
mkdir -p "${HOME}/.cache/restic"

# restic, with the stack's documents mounted read-only and the dump folder beside them.
restic() {
  docker run --rm -i --env-file "${CONFIG}" --hostname "${project}" --user "$(id -u):$(id -g)" \
    -e RESTIC_CACHE_DIR=/cache -v "${HOME}/.cache/restic:/cache" \
    -v "${project}_seaweedfs-data:/data/documents:ro" -v "${work}:/data/dump" "${IMAGE}" "$@"
}

ping() { [ -z "${HEALTHCHECK_URL}" ] || curl -fsS -m 10 --retry 3 -o /dev/null "${HEALTHCHECK_URL}$1" || true; }

backup() {
  local containers
  containers="$(docker ps --format '{{.Names}}')" || return
  restic cat config > /dev/null 2>&1 || restic init || return
  # A dump that failed halfway must not become a snapshot: dump to a file first.
  "${compose[@]}" exec -T postgres pg_dumpall -U repody > "${work}/postgres.sql" || return
  [[ -s "${work}/postgres.sql" ]] || return
  restic backup --tag postgres --host "${project}" /data/dump/postgres.sql || return
  if [[ -f compose.modular-staging.yaml ]] && grep -qx "${project}-module-postgres-1" <<< "${containers}"; then
    local mod_compose=("${compose[@]}" -f compose.yaml -f compose.modular-staging.yaml)
    "${mod_compose[@]}" exec -T module-postgres pg_dumpall -U repody_modules > "${work}/module-postgres.sql" || return
    [[ -s "${work}/module-postgres.sql" ]] || return
    restic backup --tag module-postgres --host "${project}" /data/dump/module-postgres.sql || return
  fi
  restic backup --tag documents --host "${project}" /data/documents || return
  restic forget --host "${project}" --group-by host,tags \
    --keep-daily 7 --keep-weekly 4 --keep-monthly 12 --prune || return
  echo "backed up ${project}: databases and documents"
}

check() {
  restic check --read-data-subset=5%
}

restore_user="repody_restore_$$"

restore_cluster() {
  local tag="$1" image="$2" attempt err_log
  restic restore latest --host "${project}" --tag "${tag}" --target /data/dump
  local dump="${work}/data/dump/${tag}.sql"
  [[ -s "${dump}" ]]
  # A distinct bootstrap role allows restoring every original role from pg_dumpall.
  restore_db="$(docker run -d --rm --network none -e POSTGRES_HOST_AUTH_METHOD=trust \
    -e POSTGRES_USER="${restore_user}" -e POSTGRES_DB=postgres "${image}")"
  for ((attempt=0; attempt<60; attempt++)); do
    if docker exec "${restore_db}" pg_isready -h 127.0.0.1 -U "${restore_user}" -d postgres >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done
  if [[ "${attempt}" -eq 60 ]]; then
    echo "Postgres did not start for ${tag} restore." >&2
    return 1
  fi
  err_log="${work}/${tag}-restore.err"
  if ! docker exec -i "${restore_db}" psql -Xq -U "${restore_user}" -d postgres \
    -v ON_ERROR_STOP=1 < "${dump}" >/dev/null 2>"${err_log}"; then
    echo "Postgres rejected the ${tag} dump:" >&2
    tail -n 20 "${err_log}" >&2 || true
    return 1
  fi
}

restored_count() {
  local db_name="$1" sql="$2"
  docker exec "${restore_db}" psql -XAt -U "${restore_user}" -d "${db_name}" \
    -v ON_ERROR_STOP=1 -c "${sql}"
}

restore_test() {
  local mode="${1:-}" containers
  containers="$(docker ps --format '{{.Names}}')"
  restore_cluster postgres "${POSTGRES_IMAGE}"
  local runs workflows users tenants
  runs="$(restored_count repody 'select count(*) from runs')"
  workflows="$(restored_count repody 'select count(*) from workflows')"
  echo "database restored: ${workflows} workflows, ${runs} runs"
  # The same dump holds the sign-ins (Keycloak) and the queue (Hatchet): a restore needs them too.
  users="$(restored_count keycloak "select count(*) from user_entity where realm_id = (select id from realm where name = 'repody')")"
  tenants="$(restored_count hatchet 'select count(*) from "Tenant"')"
  echo "keycloak restored: ${users} users in the repody realm; hatchet restored: ${tenants} tenants"
  [[ "${users}" -gt 0 && "${tenants}" -gt 0 ]]
  if [[ "${mode}" = "--modules" ]] || grep -qx "${project}-module-postgres-1" <<< "${containers}"; then
    docker rm -f "${restore_db}" >/dev/null
    restore_db=
    restore_cluster module-postgres "${MODULE_POSTGRES_IMAGE}"
    local cases pipelines analyses fingerprints
    cases="$(restored_count repody_core 'select count(*) from cases')"
    pipelines="$(restored_count repody_core 'select count(*) from pipeline_runs')"
    analyses="$(restored_count repody_fraud 'select count(*) from fraud_analyses')"
    fingerprints="$(restored_count repody_fraud 'select count(*) from document_fingerprints')"
    echo "modules restored: ${cases} cases, ${pipelines} pipelines, ${analyses} analyses, ${fingerprints} fingerprints"
  fi
  restic restore latest --host "${project}" --tag documents --target /data/dump
  echo "documents restored: $(find "${work}/data/documents" -type f | wc -l) files"
}

case "${1:-backup}" in
  backup) if backup; then ping ""; else ping "/fail"; exit 1; fi ;;
  check) check ;;
  restore-test)
    if [[ "$#" -gt 2 ]] || { [[ "$#" -eq 2 ]] && [[ "$2" != "--modules" ]]; }; then
      echo "usage: bash tools/backup.sh restore-test [--modules]" >&2; exit 2
    fi
    restore_test "${2:-}"
    ;;
  *) echo "usage: bash tools/backup.sh [backup|check|restore-test [--modules]]" >&2; exit 2 ;;
esac
